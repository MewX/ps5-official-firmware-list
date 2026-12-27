"""Unit tests for build_site.py: mistune GFM table parsing and static site output."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

import build_site

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_README = REPO_ROOT / "README.md"
WEB_DIR = REPO_ROOT / "web"

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
MD5_A = "1" * 32
MD5_B = "2" * 32
WAIT = "waiting for sony to update"


SAMPLE_README = f"""# PlayStation 5 Official Firmware List

## Update List files

| Ignored | Table |
| ------- | ----- |
| foo     | bar   |

```markdown
| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |
| --- | --- | --- | --- | --- | --- | --- |
| fake | 99.00.00 | Update | 2099_0101 | {SHA_A} | {MD5_A} | 100 B |
```

## The Full List

To download the latest firmware, go to: https://example.invalid/ps5/system-software/.

### 15.x
| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |
| --- | --- | --- | --- | --- | --- | --- |
| 27.01-15.00.00.01-00.00.00.0.1 | `15.00.00` | 🆙 **Update** | 2027_0115 | {SHA_A.upper()} | TODO_MD5 | 1266327552 B |
| 27.01-15.00.00.01-00.00.00.0.1 | 15.00.00 | ❤️‍🩹 Recovery | 2027_0115 | {WAIT} | {WAIT} | {WAIT} |

### 08.x
| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |
| --- | --- | --- | --- | --- | --- | --- |
| 23.02-08.20.00.06-00.00.00.0.1 | 08.20.02 sys_ex | 🆙 Update | 2023_1101 | | {MD5_B.upper()} | 811MB |
| 23.02-08.20.00.06-00.00.00.0.1 | 08.20.02 | ❤️‍🩹 Recovery | 2023_1101 | {SHA_B} | {MD5_A} | 1274MB |

### 02.x
| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |
| --- | --- | --- | --- | --- | --- | --- |
| 20.02.02.50.00.08-00.00.00.0.0 | 02.50.00 | 🆙 Update | 2021_0127 | {SHA_C} | {MD5_A} | 868224512 B |
| 20.02-02.50.00.08-00.00.00.0.0 | 02.50.00 | ❤️‍🩹 Recovery | 2021_0127 | {SHA_B} | {MD5_B} | 959MB |

### 01.x
| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |
| --- | --- | --- | --- | --- | --- | --- |
| 20.01-01.14.00.01-00.00.00.0.0 | 01.14.00 | 🆙 Update | 2020 | {SHA_A} | - | |

## Contribution Guide

| Unrelated | Columns |
| --------- | ------- |
| alpha     | beta    |
"""


class TestParseReadmeCatalog(unittest.TestCase):
    def setUp(self):
        self.catalog = build_site.parse_readme_catalog(SAMPLE_README)

    def test_decoy_tables_and_code_blocks_are_ignored(self):
        self.assertEqual([s.title for s in self.catalog.sections], ["15.x", "08.x", "02.x", "01.x"])
        self.assertEqual(self.catalog.total_entries, 7)

    def test_official_download_url_is_extracted(self):
        self.assertEqual(self.catalog.official_download_url, "https://example.invalid/ps5/system-software/")

    def test_partial_row_with_only_sha256_and_inline_markdown(self):
        entry = self.catalog.sections[0].entries[0]
        self.assertEqual(entry.version_short, "15.00.00")
        self.assertEqual(entry.kind, "sys")
        self.assertEqual(entry.kind_label, "Update")
        self.assertEqual(entry.build_date_display, "2027-01-15")
        self.assertEqual(entry.sha256, SHA_A)
        self.assertIsNone(entry.sha256_note)
        self.assertIsNone(entry.md5)
        self.assertEqual(entry.md5_note, "TODO_MD5")
        self.assertEqual(entry.size_bytes, 1266327552)
        self.assertEqual(entry.size_display, "1.18 GiB")
        self.assertEqual(entry.status, "partial")

    def test_pending_row_with_both_hashes_missing(self):
        entry = self.catalog.sections[0].entries[1]
        self.assertEqual(entry.kind, "rec")
        self.assertIsNone(entry.sha256)
        self.assertEqual(entry.sha256_note, "waiting for sony to update")
        self.assertIsNone(entry.md5)
        self.assertEqual(entry.md5_note, "waiting for sony to update")
        self.assertIsNone(entry.size_bytes)
        self.assertIsNone(entry.size_display)
        self.assertEqual(entry.size_note, "waiting for sony to update")
        self.assertEqual(entry.status, "pending")

    def test_partial_row_with_only_md5_and_sys_ex_variant(self):
        entry = self.catalog.sections[1].entries[0]
        self.assertEqual(entry.version_short, "08.20.02")
        self.assertEqual(entry.variant, "sys_ex")
        self.assertIsNone(entry.sha256)
        self.assertIsNone(entry.sha256_note)
        self.assertEqual(entry.md5, MD5_B)
        self.assertIsNone(entry.size_bytes)
        self.assertEqual(entry.size_display, "811 MB")
        self.assertEqual(entry.size_note, "approx.")
        self.assertEqual(entry.status, "partial")

    def test_dash_and_empty_cells_produce_clean_none_without_notes(self):
        entry = self.catalog.sections[3].entries[0]
        self.assertEqual(entry.build_date_display, "2020")
        self.assertEqual(entry.sha256, SHA_A)
        self.assertIsNone(entry.md5)
        self.assertIsNone(entry.md5_note)
        self.assertIsNone(entry.size_bytes)
        self.assertIsNone(entry.size_display)
        self.assertIsNone(entry.size_note)
        self.assertEqual(entry.status, "partial")

    def test_summary_counts_match_statuses(self):
        self.assertEqual(self.catalog.complete_entries, 3)
        self.assertEqual(self.catalog.partial_entries, 3)
        self.assertEqual(self.catalog.pending_entries, 1)

    def test_group_entries_pairs_even_when_long_version_has_historical_typo(self):
        groups = build_site.group_entries(self.catalog.sections[2].entries)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)

    def test_unpaired_single_row_section_groups_cleanly(self):
        groups = build_site.group_entries(self.catalog.sections[3].entries)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 1)

    def test_invalid_hex_length_is_not_accepted_as_hash(self):
        bad = (
            "## The Full List\n\n### 14.x\n"
            "| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| 26.08-14.00.00.01-00.00.00.0.1 | 14.00.00 | Update | 2026_1201 | "
            f"{'a' * 63} | {'g' * 32} | 500 B |\n"
        )
        entry = build_site.parse_readme_catalog(bad).sections[0].entries[0]
        self.assertIsNone(entry.sha256)
        self.assertEqual(entry.sha256_note, "a" * 63)
        self.assertIsNone(entry.md5)
        self.assertEqual(entry.md5_note, "g" * 32)
        self.assertEqual(entry.status, "pending")
        self.assertEqual(entry.size_display, "500 B")

    def test_readme_without_tables_raises(self):
        with self.assertRaises(build_site.SiteBuildError):
            build_site.parse_readme_catalog("# Empty\n\n## The Full List\n\nNothing yet.\n")

    def test_table_without_body_rows_is_skipped(self):
        empty_section = (
            "## The Full List\n\n### 15.x\n"
            "| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n\n"
            "### 14.x\n"
            "| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            f"| 26.08-14.00.00.01-00.00.00.0.1 | 14.00.00 | Update | 2026_1201 | {SHA_A} | {MD5_A} | 1024 B |\n"
        )
        catalog = build_site.parse_readme_catalog(empty_section)
        self.assertEqual([s.title for s in catalog.sections], ["14.x"])
        self.assertEqual(catalog.sections[0].entries[0].size_display, "1.0 KiB")


class TestBuildSiteOutput(unittest.TestCase):
    def build_from_text(self, markdown_text: str) -> tuple[Path, build_site.Catalog]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        readme = root / "README.md"
        readme.write_text(markdown_text, encoding="utf-8", newline="\n")
        out_dir = root / "dist"
        catalog = build_site.build_site(
            readme_path=readme,
            web_dir=WEB_DIR,
            output_dir=out_dir,
            generated_at="2026-12-27T12:00:00Z",
        )
        return out_dir, catalog

    def test_generates_all_expected_artifacts(self):
        out_dir, _ = self.build_from_text(SAMPLE_README)
        for rel in (
            "index.html",
            "firmwares.json",
            "latest.json",
            "robots.txt",
            "sitemap.xml",
            "_headers",
            "assets/style.css",
            "assets/app.js",
        ):
            self.assertTrue((out_dir / rel).is_file(), f"expected generated file: {rel}")

    def test_html_has_proper_header_footer_and_no_unreplaced_placeholders(self):
        out_dir, _ = self.build_from_text(SAMPLE_README)
        html_text = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('<header class="site-header">', html_text)
        self.assertIn('<footer class="site-footer">', html_text)
        self.assertIn("not affiliated with", html_text)
        self.assertIn("2026-12-27T12:00:00Z", html_text)
        self.assertEqual(re.findall(r"\{\{[A-Z0-9_]+\}\}", html_text), [])

    def test_missing_hashes_do_not_get_copy_buttons(self):
        out_dir, _ = self.build_from_text(SAMPLE_README)
        html_text = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'data-copy="{SHA_A}"', html_text)
        self.assertNotIn('data-copy="TODO_MD5"', html_text)
        self.assertNotIn('data-copy="waiting for sony to update"', html_text)
        self.assertIn("TODO_MD5", html_text)
        self.assertIn("waiting for sony to update", html_text)
        self.assertIn("Pending / Partial (4)", html_text)

    def test_json_outputs_use_null_for_missing_fields(self):
        out_dir, _ = self.build_from_text(SAMPLE_README)
        firmwares = json.loads((out_dir / "firmwares.json").read_text(encoding="utf-8"))
        latest = json.loads((out_dir / "latest.json").read_text(encoding="utf-8"))

        self.assertEqual(firmwares["summary"]["total_entries"], 7)
        self.assertEqual(firmwares["summary"]["partial_entries"], 3)
        self.assertEqual(firmwares["summary"]["pending_entries"], 1)

        first_sys = firmwares["sections"][0]["entries"][0]
        first_rec = firmwares["sections"][0]["entries"][1]
        self.assertEqual(first_sys["sha256"], SHA_A)
        self.assertIsNone(first_sys["md5"])
        self.assertEqual(first_sys["md5_note"], "TODO_MD5")
        self.assertIsNone(first_rec["sha256"])
        self.assertIsNone(first_rec["md5"])
        self.assertIsNone(first_rec["size_bytes"])

        self.assertEqual(latest["version_short"], "15.00.00")
        self.assertEqual(len(latest["images"]), 2)
        self.assertEqual(latest["images"][0]["status"], "partial")
        self.assertEqual(latest["images"][1]["status"], "pending")

    def test_html_special_characters_are_escaped(self):
        xss_readme = (
            "## The Full List\n\n### 14.x\n"
            "| Firmware Version (Long) | Version (Short) | Type | Build Date | sha256 | md5 checksum | size |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| 26.08-<script>alert(1)</script> | 14.00.00 | Update | 2026_1201 | "
            f"{SHA_A} | <b>pending</b> | 100 B |\n"
        )
        out_dir, _ = self.build_from_text(xss_readme)
        html_text = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)
        self.assertNotIn("<b>pending</b>", html_text)


class TestAgainstRealReadme(unittest.TestCase):
    """End-to-end regression test against the repository's committed README.md."""

    def test_real_readme_parses_and_builds_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist"
            catalog = build_site.build_site(
                readme_path=REAL_README,
                web_dir=WEB_DIR,
                output_dir=out_dir,
            )

            self.assertGreaterEqual(len(catalog.sections), 14)
            self.assertGreaterEqual(catalog.total_entries, 130)
            self.assertEqual(catalog.sections[-1].title, "01.x")

            sys_ex_entries = [e for e in catalog.entries if e.variant == "sys_ex"]
            self.assertGreaterEqual(len(sys_ex_entries), 3)

            for entry in catalog.entries:
                if entry.sha256 is not None:
                    self.assertRegex(entry.sha256, r"^[0-9a-f]{64}$")
                if entry.md5 is not None:
                    self.assertRegex(entry.md5, r"^[0-9a-f]{32}$")

            html_text = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn(catalog.latest_group[0].version_short, html_text)
            firmwares = json.loads((out_dir / "firmwares.json").read_text(encoding="utf-8"))
            self.assertEqual(firmwares["summary"]["total_entries"], catalog.total_entries)

    def test_cli_main_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist"
            exit_code = build_site.main(
                ["--readme", str(REAL_README), "--web-dir", str(WEB_DIR), "--output", str(out_dir)]
            )
            self.assertEqual(exit_code, 0)
            self.assertTrue((out_dir / "index.html").is_file())


if __name__ == "__main__":
    unittest.main()
