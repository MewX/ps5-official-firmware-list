#!/usr/bin/env python3
"""Generate the static PS5 firmware checksum website from README.md.

README.md remains the single source of truth for the firmware tables. This
script parses those Markdown tables via mistune's GFM table AST plugin, validates
each checksum and size field independently (so partial or placeholder rows never
break the build), and emits a pre-rendered static site plus JSON endpoints ready
for Cloudflare Pages.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import mistune

import ps5fw

DEFAULT_SITE_URL = "https://ps5.mewx.org"
DEFAULT_REPO_URL = "https://github.com/MewX/ps5-official-firmware-list"
DEFAULT_OFFICIAL_DOWNLOAD_URL = "https://www.playstation.com/en-us/support/hardware/ps5/system-software/"

SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")
EXACT_BYTES_RE = re.compile(r"^(\d[\d,]*)\s*B$", re.IGNORECASE)
APPROX_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(KB|KiB|MB|MiB|GB|GiB)$", re.IGNORECASE)
BUILD_DATE_RE = re.compile(r"^(\d{4})_(\d{2})(\d{2})$")
URL_RE = re.compile(r"https?://[^\s<>)\"']+")
SECTION_TITLE_RE = re.compile(r"^(\d+)\.x$")

PLACEHOLDER_DASHES = {"", "-", "--", "—", "n/a", "na", "tbd", "?"}

# Canonical column keys mapped from normalized Markdown table headers.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "version_long": ("firmware version (long)", "version (long)", "long version", "firmware version"),
    "version_short": ("version (short)", "short version", "version"),
    "type": ("type", "image type", "kind"),
    "build_date": ("build date", "date", "build"),
    "sha256": ("sha256", "sha-256", "sha256 checksum"),
    "md5": ("md5 checksum", "md5"),
    "size": ("size", "file size"),
}


class SiteBuildError(Exception):
    """Raised when README.md or site templates cannot be built."""


@dataclass(frozen=True)
class FirmwareEntry:
    section: str
    major: str
    version_long: str
    version_short: str
    version_raw: str
    variant: str | None
    kind: str
    kind_label: str
    build_date_raw: str
    build_date_display: str
    sha256: str | None
    sha256_note: str | None
    md5: str | None
    md5_note: str | None
    size_bytes: int | None
    size_raw: str
    size_display: str | None
    size_note: str | None
    status: str  # "complete" | "partial" | "pending"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FirmwareSection:
    title: str
    major: str
    entries: tuple[FirmwareEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "major": self.major,
            "count": len(self.entries),
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass(frozen=True)
class Catalog:
    sections: tuple[FirmwareSection, ...]
    official_download_url: str

    @property
    def entries(self) -> list[FirmwareEntry]:
        return [entry for section in self.sections for entry in section.entries]

    @property
    def total_entries(self) -> int:
        return sum(len(section.entries) for section in self.sections)

    @property
    def complete_entries(self) -> int:
        return sum(1 for entry in self.entries if entry.status == "complete")

    @property
    def partial_entries(self) -> int:
        return sum(1 for entry in self.entries if entry.status == "partial")

    @property
    def pending_entries(self) -> int:
        return sum(1 for entry in self.entries if entry.status == "pending")

    @property
    def latest_group(self) -> tuple[FirmwareEntry, ...]:
        """The newest release group (usually Update + Recovery, or a single entry)."""
        for section in self.sections:
            if section.entries:
                groups = group_entries(section.entries)
                return groups[0]
        return ()


# --- Markdown AST parsing ---------------------------------------------------


def _ast_plain_text(node: dict[str, Any]) -> str:
    """Extract clean plain text from a mistune AST node."""
    node_type = node.get("type")
    if node_type == "softbreak":
        return " "
    if node_type == "linebreak":
        return " "
    if "raw" in node and isinstance(node["raw"], str):
        return node["raw"]
    children = node.get("children")
    if isinstance(children, list):
        return "".join(_ast_plain_text(child) for child in children)
    return ""


def _normalize_header(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _resolve_columns(headers: list[str]) -> dict[str, int]:
    """Map canonical field names to column indices from a Markdown table header."""
    normalized = [_normalize_header(h) for h in headers]
    mapping: dict[str, int] = {}
    for canonical, aliases in HEADER_ALIASES.items():
        for idx, name in enumerate(normalized):
            if name in aliases:
                mapping[canonical] = idx
                break
    return mapping


def _parse_version_short(raw: str) -> tuple[str, str | None]:
    parts = raw.split(None, 1)
    if not parts:
        return "", None
    version = parts[0]
    variant = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    return version, variant


def _parse_kind(raw: str) -> tuple[str, str]:
    lowered = raw.lower()
    if "update" in lowered:
        return "sys", "Update"
    if "recovery" in lowered:
        return "rec", "Recovery"
    cleaned = re.sub(r"^[^\w]+", "", raw).strip()
    return "other", cleaned or raw.strip() or "Other"


def _format_build_date(raw: str) -> str:
    match = BUILD_DATE_RE.match(raw)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    return raw


def _parse_hash(raw: str, pattern: re.Pattern[str]) -> tuple[str | None, str | None]:
    cleaned = raw.strip()
    if pattern.match(cleaned):
        return cleaned.lower(), None
    if cleaned.lower() in PLACEHOLDER_DASHES:
        return None, None
    return None, cleaned


def format_exact_bytes(num_bytes: int) -> str:
    """Format an exact byte count with unambiguous IEC units (GiB / MiB / KiB)."""
    gib = 1024**3
    mib = 1024**2
    kib = 1024
    if num_bytes >= gib:
        return f"{num_bytes / gib:.2f} GiB"
    if num_bytes >= mib:
        return f"{num_bytes / mib:.1f} MiB"
    if num_bytes >= kib:
        return f"{num_bytes / kib:.1f} KiB"
    return f"{num_bytes} B"


def _parse_size(raw: str) -> tuple[int | None, str | None, str | None]:
    cleaned = raw.strip()
    exact = EXACT_BYTES_RE.match(cleaned)
    if exact:
        size_bytes = int(exact.group(1).replace(",", ""))
        return size_bytes, format_exact_bytes(size_bytes), None

    approx = APPROX_SIZE_RE.match(cleaned)
    if approx:
        unit = approx.group(2)
        unit_norm = unit.upper() if len(unit) == 2 else unit[0].upper() + unit[1:].lower()
        return None, f"{approx.group(1)} {unit_norm}", "approx."

    if cleaned.lower() in PLACEHOLDER_DASHES:
        return None, None, None
    return None, None, cleaned


def _row_status(sha256: str | None, md5: str | None) -> str:
    if sha256 and md5:
        return "complete"
    if sha256 or md5:
        return "partial"
    return "pending"


def _extract_table_rows(table_node: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    headers: list[str] = []
    rows: list[list[str]] = []
    for child in table_node.get("children", []):
        ctype = child.get("type")
        if ctype == "table_head":
            head_children = child.get("children", [])
            if head_children and head_children[0].get("type") == "table_row":
                head_cells = head_children[0].get("children", [])
            else:
                head_cells = head_children
            headers = [_ast_plain_text(cell).strip() for cell in head_cells]
        elif ctype == "table_body":
            for row_node in child.get("children", []):
                if row_node.get("type") != "table_row":
                    continue
                cells = [_ast_plain_text(cell).strip() for cell in row_node.get("children", [])]
                rows.append(cells)
    return headers, rows


def parse_readme_catalog(markdown_text: str) -> Catalog:
    """Parse README.md firmware tables into a typed Catalog using mistune."""
    parser = mistune.create_markdown(renderer="ast", plugins=["table"])
    tokens = parser(markdown_text)

    in_full_list = False
    current_section_title: str | None = None
    current_major: str | None = None
    section_entries: dict[str, list[FirmwareEntry]] = {}
    section_order: list[tuple[str, str]] = []
    official_url = DEFAULT_OFFICIAL_DOWNLOAD_URL

    for node in tokens:
        ntype = node.get("type")

        if ntype == "heading":
            level = node.get("attrs", {}).get("level")
            text = _ast_plain_text(node).strip()
            if level == 2:
                if text == "The Full List":
                    in_full_list = True
                    current_section_title = None
                    current_major = None
                elif in_full_list:
                    in_full_list = False
                    current_section_title = None
                    current_major = None
            elif level == 3 and in_full_list:
                match = SECTION_TITLE_RE.match(text)
                if match:
                    current_section_title = text
                    current_major = match.group(1)
                    if current_section_title not in section_entries:
                        section_entries[current_section_title] = []
                        section_order.append((current_section_title, current_major))
                else:
                    current_section_title = None
                    current_major = None
            continue

        if not in_full_list:
            continue

        if ntype == "paragraph" and current_section_title is None:
            para_text = _ast_plain_text(node)
            url_match = URL_RE.search(para_text)
            if url_match:
                official_url = url_match.group(0).rstrip(".,;:")
            continue

        if ntype == "table" and current_section_title and current_major:
            headers, rows = _extract_table_rows(node)
            col_map = _resolve_columns(headers)
            if "version_short" not in col_map and "version_long" not in col_map:
                continue

            def cell_value(cells: list[str], key: str, cols: dict[str, int] = col_map) -> str:
                idx = cols.get(key)
                if idx is None or idx >= len(cells):
                    return ""
                return cells[idx].strip()

            for cells in rows:
                if not any(cell.strip() for cell in cells):
                    continue
                version_long = cell_value(cells, "version_long")
                version_raw = cell_value(cells, "version_short")
                version_short, variant = _parse_version_short(version_raw)
                kind, kind_label = _parse_kind(cell_value(cells, "type"))
                build_date_raw = cell_value(cells, "build_date")
                build_date_display = _format_build_date(build_date_raw)
                sha256, sha256_note = _parse_hash(cell_value(cells, "sha256"), SHA256_RE)
                md5, md5_note = _parse_hash(cell_value(cells, "md5"), MD5_RE)
                size_raw = cell_value(cells, "size")
                size_bytes, size_display, size_note = _parse_size(size_raw)
                status = _row_status(sha256, md5)

                section_entries[current_section_title].append(
                    FirmwareEntry(
                        section=current_section_title,
                        major=current_major,
                        version_long=version_long,
                        version_short=version_short or version_long,
                        version_raw=version_raw,
                        variant=variant,
                        kind=kind,
                        kind_label=kind_label,
                        build_date_raw=build_date_raw,
                        build_date_display=build_date_display,
                        sha256=sha256,
                        sha256_note=sha256_note,
                        md5=md5,
                        md5_note=md5_note,
                        size_bytes=size_bytes,
                        size_raw=size_raw,
                        size_display=size_display,
                        size_note=size_note,
                        status=status,
                    )
                )

    sections = tuple(
        FirmwareSection(title=title, major=major, entries=tuple(section_entries[title]))
        for title, major in section_order
        if section_entries[title]
    )
    if not sections:
        raise SiteBuildError("No firmware tables were found under '## The Full List'.")

    return Catalog(sections=sections, official_download_url=official_url)


def group_entries(entries: tuple[FirmwareEntry, ...]) -> list[tuple[FirmwareEntry, ...]]:
    """Group adjacent rows belonging to the same short version and build date.

    This visually pairs Update and Recovery rows while cleanly handling single
    unpaired rows (e.g., 01.x updates or a brand-new release waiting for Recovery).
    """
    groups: list[list[FirmwareEntry]] = []
    for entry in entries:
        key = (entry.version_short, entry.build_date_raw)
        if groups and (groups[-1][0].version_short, groups[-1][0].build_date_raw) == key:
            groups[-1].append(entry)
        else:
            groups.append([entry])
    return [tuple(group) for group in groups]


# --- HTML rendering ---------------------------------------------------------


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _render_hash_row(algo_label: str, digest: str | None, note: str | None) -> str:
    algo_attr = algo_label.lower().replace("-", "")
    if digest:
        return (
            f'<div class="hash-line" data-algo="{algo_attr}">'
            f'<span class="hash-tag">{_esc(algo_label)}</span>'
            f'<code class="hash-value">{_esc(digest)}</code>'
            f'<button type="button" class="copy-btn" data-copy="{_esc(digest)}" '
            f'aria-label="Copy {_esc(algo_label)} checksum" title="Copy {_esc(algo_label)}">'
            f'<span class="copy-btn-label">Copy</span>'
            f"</button>"
            f"</div>"
        )
    fallback_text = note or "Not yet recorded"
    return (
        f'<div class="hash-line hash-line--missing" data-algo="{algo_attr}">'
        f'<span class="hash-tag">{_esc(algo_label)}</span>'
        f'<span class="hash-missing" title="{_esc(fallback_text)}">{_esc(fallback_text)}</span>'
        f"</div>"
    )


def _render_size_cell(entry: FirmwareEntry) -> str:
    if entry.size_bytes is not None and entry.size_display:
        exact_fmt = f"{entry.size_bytes:,} B"
        return (
            f'<div class="cell-stack">'
            f'<div class="size-primary">{_esc(entry.size_display)}</div>'
            f'<div class="size-secondary" title="Exact file size in bytes">{_esc(exact_fmt)}</div>'
            f"</div>"
        )
    if entry.size_display:
        sub = f'<div class="size-secondary">{_esc(entry.size_note)}</div>' if entry.size_note else ""
        return f'<div class="cell-stack"><div class="size-primary">{_esc(entry.size_display)}</div>{sub}</div>'
    note = entry.size_note or "Pending"
    return f'<span class="cell-pending">{_esc(note)}</span>'


def _render_type_badge(entry: FirmwareEntry) -> str:
    kind_class = f"badge--{entry.kind}" if entry.kind in {"sys", "rec"} else "badge--other"
    status_pill = ""
    if entry.status == "partial":
        status_pill = (
            '<span class="status-pill status-pill--partial" title="One checksum is still pending">Partial</span>'
        )
    elif entry.status == "pending":
        status_pill = '<span class="status-pill status-pill--pending" title="Checksums pending">Pending</span>'
    return (
        f'<div class="type-stack">'
        f'<span class="badge {kind_class}">{_esc(entry.kind_label)}</span>'
        f"{status_pill}"
        f"</div>"
    )


def _render_entry_row(entry: FirmwareEntry, *, group_pos: str, group_parity: int) -> str:
    search_tokens = " ".join(
        part
        for part in (
            entry.section,
            entry.version_long,
            entry.version_raw,
            entry.version_short,
            entry.kind_label,
            entry.kind,
            entry.build_date_raw,
            entry.build_date_display,
            entry.sha256 or "",
            entry.md5 or "",
            entry.size_raw,
            entry.status,
        )
        if part
    ).lower()

    variant_html = (
        f'<span class="variant-tag">{_esc(entry.variant)}</span>' if entry.variant else ""
    )
    long_html = (
        f'<div class="version-long">{_esc(entry.version_long)}</div>' if entry.version_long else ""
    )

    row_classes = [
        "fw-row",
        f"fw-row--{entry.status}",
        f"fw-row--group-{group_pos}",
        f"fw-row--parity-{group_parity}",
    ]
    attrs = [
        f'class="{" ".join(row_classes)}"',
        f'data-section="{_esc(entry.section)}"',
        f'data-kind="{_esc(entry.kind)}"',
        f'data-status="{_esc(entry.status)}"',
        f'data-version="{_esc(entry.version_short)}"',
        f'data-build="{_esc(entry.build_date_display)}"',
        f'data-sha256="{_esc(entry.sha256 or "")}"',
        f'data-md5="{_esc(entry.md5 or "")}"',
        f'data-search="{_esc(search_tokens)}"',
    ]

    return (
        f"<tr {' '.join(attrs)}>"
        f'<td class="col-version" data-label="Version">'
        f'<div class="cell-stack">'
        f'<div class="version-short-wrap">'
        f'<span class="version-short">{_esc(entry.version_short)}</span>{variant_html}'
        f"</div>"
        f"{long_html}"
        f"</div>"
        f"</td>"
        f'<td class="col-type" data-label="Type">{_render_type_badge(entry)}</td>'
        f'<td class="col-date" data-label="Build Date">'
        f'<span class="mono-cell">{_esc(entry.build_date_display)}</span>'
        f"</td>"
        f'<td class="col-size" data-label="Size">{_render_size_cell(entry)}</td>'
        f'<td class="col-hashes" data-label="Checksums">'
        f'<div class="hash-stack">'
        f"{_render_hash_row('SHA-256', entry.sha256, entry.sha256_note)}"
        f"{_render_hash_row('MD5', entry.md5, entry.md5_note)}"
        f"</div>"
        f"</td>"
        f"</tr>"
    )


def render_latest_card(catalog: Catalog) -> str:
    group = catalog.latest_group
    if not group:
        return ""
    head = group[0]
    rows_html: list[str] = []
    for entry in group:
        if entry.sha256:
            short_hash = f"{entry.sha256[:12]}…{entry.sha256[-8:]}"
            hash_ui = (
                f'<code class="latest-hash" title="{_esc(entry.sha256)}">{_esc(short_hash)}</code>'
                f'<button type="button" class="copy-btn copy-btn--dark" data-copy="{_esc(entry.sha256)}" '
                f'aria-label="Copy latest {_esc(entry.kind_label)} SHA-256">'
                f'<span class="copy-btn-label">Copy SHA-256</span></button>'
            )
        elif entry.md5:
            short_hash = f"{entry.md5[:10]}…{entry.md5[-6:]}"
            hash_ui = (
                f'<code class="latest-hash" title="{_esc(entry.md5)}">MD5 { _esc(short_hash) }</code>'
                f'<button type="button" class="copy-btn copy-btn--dark" data-copy="{_esc(entry.md5)}" '
                f'aria-label="Copy latest {_esc(entry.kind_label)} MD5">'
                f'<span class="copy-btn-label">Copy MD5</span></button>'
            )
        else:
            note = entry.sha256_note or entry.md5_note or "Pending Sony update"
            hash_ui = f'<span class="latest-pending">{_esc(note)}</span>'

        size_meta = entry.size_display or entry.size_note or "Size pending"
        rows_html.append(
            f'<div class="latest-item">'
            f'<div class="latest-item-top">'
            f'<span class="badge badge--{_esc(entry.kind)} badge--on-dark">{_esc(entry.kind_label)}</span>'
            f'<span class="latest-size">{_esc(size_meta)}</span>'
            f"</div>"
            f'<div class="latest-item-hash">{hash_ui}</div>'
            f"</div>"
        )

    section_anchor = f"fw-{head.major}"
    return (
        f'<aside class="latest-card" aria-label="Latest PS5 Firmware">'
        f'<div class="latest-card-eyebrow">'
        f'<span class="latest-dot" aria-hidden="true"></span>'
        f"<span>Latest Tracked Firmware</span>"
        f'<span class="latest-date">{_esc(head.build_date_display)}</span>'
        f"</div>"
        f'<div class="latest-version">{_esc(head.version_short)}</div>'
        f'<div class="latest-long">{_esc(head.version_long)}</div>'
        f'<div class="latest-items">{"".join(rows_html)}</div>'
        f'<div class="latest-actions">'
        f'<a class="btn btn--primary" href="{_esc(catalog.official_download_url)}" '
        f'target="_blank" rel="noopener noreferrer">Official Sony Download Page</a>'
        f'<a class="btn btn--ghost-dark" href="#{_esc(section_anchor)}">Inspect in Table</a>'
        f"</div>"
        f"</aside>"
    )


def render_section_pills(catalog: Catalog) -> str:
    pills = [
        '<button type="button" class="pill pill--section is-active" data-section-filter="all" aria-pressed="true">'
        "All Versions</button>"
    ]
    for section in catalog.sections:
        pills.append(
            f'<button type="button" class="pill pill--section" '
            f'data-section-filter="{_esc(section.title)}" aria-pressed="false">'
            f"{_esc(section.title)}</button>"
        )
    return "\n".join(pills)


def render_sections_html(catalog: Catalog) -> str:
    blocks: list[str] = []
    for section in catalog.sections:
        groups = group_entries(section.entries)
        rows_html: list[str] = []
        for g_idx, group in enumerate(groups):
            parity = g_idx % 2
            g_len = len(group)
            for idx, entry in enumerate(group):
                if g_len == 1:
                    pos = "single"
                elif idx == 0:
                    pos = "first"
                elif idx == g_len - 1:
                    pos = "last"
                else:
                    pos = "middle"
                rows_html.append(_render_entry_row(entry, group_pos=pos, group_parity=parity))

        section_id = f"fw-{section.major}"
        count = len(section.entries)
        plural = "image" if count == 1 else "images"
        blocks.append(
            f'<section class="fw-section" id="{_esc(section_id)}" data-section="{_esc(section.title)}">'
            f'<div class="fw-section-header">'
            f'<div class="fw-section-title-group">'
            f'<h2 class="fw-section-title">Firmware {_esc(section.title)}</h2>'
            f'<span class="fw-section-count" data-section-count>{count} {plural}</span>'
            f"</div>"
            f'<a class="fw-section-anchor" href="#{_esc(section_id)}" aria-label="Link to {_esc(section.title)}">#</a>'
            f"</div>"
            f'<div class="table-card">'
            f'<table class="fw-table">'
            f"<thead><tr>"
            f'<th scope="col" class="col-version">Version</th>'
            f'<th scope="col" class="col-type">Type</th>'
            f'<th scope="col" class="col-date">Build Date</th>'
            f'<th scope="col" class="col-size">Size</th>'
            f'<th scope="col" class="col-hashes">Checksums (SHA-256 / MD5)</th>'
            f"</tr></thead>"
            f'<tbody>{"".join(rows_html)}</tbody>'
            f"</table>"
            f"</div>"
            f"</section>"
        )
    return "\n".join(blocks)


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


def build_json_payloads(
    catalog: Catalog,
    *,
    generated_at: str,
    site_url: str,
    repo_url: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    firmwares_payload = {
        "schema_version": 1,
        "generated_at": generated_at,
        "source": f"{repo_url}/blob/main/README.md",
        "site_url": site_url,
        "official_download_url": catalog.official_download_url,
        "summary": {
            "sections": len(catalog.sections),
            "total_entries": catalog.total_entries,
            "complete_entries": catalog.complete_entries,
            "partial_entries": catalog.partial_entries,
            "pending_entries": catalog.pending_entries,
        },
        "sections": [section.to_dict() for section in catalog.sections],
    }

    latest_group = catalog.latest_group
    latest_payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": generated_at,
        "official_download_url": catalog.official_download_url,
        "version_short": latest_group[0].version_short if latest_group else None,
        "version_long": latest_group[0].version_long if latest_group else None,
        "build_date_raw": latest_group[0].build_date_raw if latest_group else None,
        "build_date": latest_group[0].build_date_display if latest_group else None,
        "images": [entry.to_dict() for entry in latest_group],
    }
    return firmwares_payload, latest_payload


def build_site(
    *,
    readme_path: Path,
    web_dir: Path,
    output_dir: Path,
    site_url: str = DEFAULT_SITE_URL,
    repo_url: str = DEFAULT_REPO_URL,
    generated_at: str | None = None,
) -> Catalog:
    """Parse README.md and write the complete static site into output_dir."""
    readme_text = ps5fw.read_raw(readme_path)
    catalog = parse_readme_catalog(readme_text)

    if generated_at is None:
        now = dt.datetime.now(dt.UTC)
        generated_at = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    generated_date = generated_at.split("T", 1)[0]
    current_year = generated_date[:4]

    template_path = web_dir / "template.html"
    css_src = web_dir / "style.css"
    js_src = web_dir / "app.js"
    headers_src = web_dir / "_headers"

    for required in (template_path, css_src, js_src):
        if not required.is_file():
            raise SiteBuildError(f"Missing required web asset: {required}")

    output_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = output_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    shutil.copyfile(css_src, assets_dir / "style.css")
    shutil.copyfile(js_src, assets_dir / "app.js")
    if headers_src.is_file():
        shutil.copyfile(headers_src, output_dir / "_headers")

    css_ver = _file_hash(css_src)
    js_ver = _file_hash(js_src)

    incomplete_count = catalog.partial_entries + catalog.pending_entries
    incomplete_stat = (
        f'<div class="hero-stat hero-stat--warn">'
        f'<span class="hero-stat-value">{incomplete_count}</span>'
        f'<span class="hero-stat-label">Partial / Pending</span>'
        f"</div>"
        if incomplete_count > 0
        else ""
    )
    incomplete_filter = (
        f'<button type="button" class="pill pill--filter" data-status-filter="incomplete" aria-pressed="false">'
        f"Pending / Partial ({incomplete_count})</button>"
        if incomplete_count > 0
        else ""
    )

    latest_ver = catalog.latest_group[0].version_short if catalog.latest_group else "N/A"
    major_range = (
        f"{catalog.sections[-1].title} – {catalog.sections[0].title}"
        if len(catalog.sections) >= 2
        else (catalog.sections[0].title if catalog.sections else "")
    )
    site_url_clean = site_url.rstrip("/")
    repo_url_clean = repo_url.rstrip("/")

    replacements = {
        "{{SITE_URL}}": _esc(site_url_clean),
        "{{REPO_URL}}": _esc(repo_url_clean),
        "{{OFFICIAL_DOWNLOAD_URL}}": _esc(catalog.official_download_url),
        "{{CSS_VERSION}}": css_ver,
        "{{JS_VERSION}}": js_ver,
        "{{LATEST_VERSION}}": _esc(latest_ver),
        "{{TOTAL_ENTRIES}}": str(catalog.total_entries),
        "{{COMPLETE_ENTRIES}}": str(catalog.complete_entries),
        "{{SECTION_COUNT}}": str(len(catalog.sections)),
        "{{MAJOR_RANGE}}": _esc(major_range),
        "{{INCOMPLETE_STAT_HTML}}": incomplete_stat,
        "{{INCOMPLETE_FILTER_HTML}}": incomplete_filter,
        "{{LATEST_CARD_HTML}}": render_latest_card(catalog),
        "{{SECTION_PILLS_HTML}}": render_section_pills(catalog),
        "{{SECTIONS_HTML}}": render_sections_html(catalog),
        "{{GENERATED_AT}}": _esc(generated_at),
        "{{GENERATED_DATE}}": _esc(generated_date),
        "{{CURRENT_YEAR}}": _esc(current_year),
    }

    html_output = template_path.read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        html_output = html_output.replace(placeholder, value)

    unreplaced = re.findall(r"\{\{[A-Z0-9_]+\}\}", html_output)
    if unreplaced:
        raise SiteBuildError(f"Unreplaced template placeholders: {', '.join(sorted(set(unreplaced)))}")

    (output_dir / "index.html").write_text(html_output, encoding="utf-8", newline="\n")

    firmwares_payload, latest_payload = build_json_payloads(
        catalog,
        generated_at=generated_at,
        site_url=site_url_clean,
        repo_url=repo_url_clean,
    )
    (output_dir / "firmwares.json").write_text(
        json.dumps(firmwares_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / "latest.json").write_text(
        json.dumps(latest_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {site_url_clean}/sitemap.xml\n",
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{_esc(site_url_clean)}/</loc><lastmod>{_esc(generated_date)}</lastmod></url>\n"
        "</urlset>\n",
        encoding="utf-8",
        newline="\n",
    )

    return catalog


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--readme", type=Path, default=Path("README.md"))
    parser.add_argument("--web-dir", type=Path, default=Path("web"))
    parser.add_argument("--output", type=Path, default=Path("dist"))
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL)
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    parser.add_argument("--generated-at", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    catalog = build_site(
        readme_path=args.readme,
        web_dir=args.web_dir,
        output_dir=args.output,
        site_url=args.site_url,
        repo_url=args.repo_url,
        generated_at=args.generated_at,
    )
    print(
        f"Built site in {args.output}: {len(catalog.sections)} sections, "
        f"{catalog.total_entries} entries "
        f"({catalog.complete_entries} complete, {catalog.partial_entries} partial, "
        f"{catalog.pending_entries} pending)."
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SiteBuildError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
