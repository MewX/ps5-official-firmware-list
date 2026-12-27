(function () {
  "use strict";

  const root = document.documentElement;
  const searchInput = document.getElementById("search-input");
  const searchClear = document.getElementById("search-clear");
  const searchKbd = document.querySelector(".search-kbd");
  const verifyBanner = document.getElementById("verify-banner");
  const visibleCountEl = document.getElementById("visible-count");
  const resetBtn = document.getElementById("reset-filters");
  const emptyState = document.getElementById("empty-state");
  const emptyResetBtn = document.getElementById("empty-reset");
  const toastEl = document.getElementById("toast");

  const kindButtons = Array.from(document.querySelectorAll("[data-kind-filter]"));
  const statusButtons = Array.from(document.querySelectorAll("[data-status-filter]"));
  const sectionButtons = Array.from(document.querySelectorAll("[data-section-filter]"));
  const sections = Array.from(document.querySelectorAll(".fw-section"));
  const rows = Array.from(document.querySelectorAll(".fw-row"));
  const totalRows = rows.length;

  const state = {
    query: "",
    kind: "all",
    onlyIncomplete: false,
    section: "all",
  };

  // --- Theme toggle ---------------------------------------------------------

  const themeToggle = document.getElementById("theme-toggle");
  const themeToggleText = document.getElementById("theme-toggle-text");

  function syncThemeLabel() {
    if (!themeToggleText) return;
    const dark = root.getAttribute("data-theme") === "dark";
    themeToggleText.textContent = dark ? "Dark" : "Light";
  }

  if (themeToggle) {
    syncThemeLabel();
    themeToggle.addEventListener("click", () => {
      const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try {
        localStorage.setItem("ps5fw-theme", next);
      } catch (_err) {
        // Ignore storage errors in private browsing modes.
      }
      syncThemeLabel();
    });
  }

  // --- Mobile nav toggle ----------------------------------------------------

  const navToggle = document.getElementById("nav-toggle");
  const primaryNav = document.getElementById("primary-nav");

  if (navToggle && primaryNav) {
    navToggle.addEventListener("click", () => {
      const open = primaryNav.classList.toggle("is-open");
      navToggle.setAttribute("aria-expanded", String(open));
    });
    primaryNav.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        primaryNav.classList.remove("is-open");
        navToggle.setAttribute("aria-expanded", "false");
      });
    });
  }

  // --- Toast helper ---------------------------------------------------------

  let toastTimer = null;

  function showToast(message) {
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toastEl.hidden = true;
    }, 2200);
  }

  // --- Copy buttons ---------------------------------------------------------

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  }

  document.addEventListener("click", async (event) => {
    const btn = event.target.closest(".copy-btn");
    if (!btn) return;
    const value = btn.getAttribute("data-copy");
    if (!value) return;

    const label = btn.querySelector(".copy-btn-label");
    const originalText = label ? label.textContent : btn.textContent;
    try {
      await copyText(value);
      btn.classList.add("is-copied");
      if (label) label.textContent = "Copied";
      showToast("Copied to clipboard");
      window.setTimeout(() => {
        btn.classList.remove("is-copied");
        if (label) label.textContent = originalText;
      }, 1500);
    } catch (_err) {
      showToast("Could not copy automatically — please copy manually");
    }
  });

  // --- Instant hash lookup + filtering -------------------------------------

  const SHA256_RE = /^[0-9a-f]{64}$/;
  const MD5_RE = /^[0-9a-f]{32}$/;

  function setVerifyBanner(compactQuery, exactMatches) {
    if (!verifyBanner) return;

    const isSha256 = SHA256_RE.test(compactQuery);
    const isMd5 = MD5_RE.test(compactQuery);
    if (!isSha256 && !isMd5) {
      verifyBanner.hidden = true;
      verifyBanner.textContent = "";
      verifyBanner.classList.remove("verify-banner--miss");
      return;
    }

    const algo = isSha256 ? "SHA-256" : "MD5";
    verifyBanner.hidden = false;
    verifyBanner.textContent = "";

    const titleEl = document.createElement("div");
    titleEl.className = "verify-banner-title";
    const detailEl = document.createElement("div");
    detailEl.className = "verify-banner-detail";

    if (exactMatches.length > 0) {
      verifyBanner.classList.remove("verify-banner--miss");
      const first = exactMatches[0];
      const kind = first.dataset.kind === "sys" ? "Update" : first.dataset.kind === "rec" ? "Recovery" : "Image";
      const status = first.dataset.status;
      const partialNote =
        status === "partial"
          ? " — Note: companion checksum for this entry is not yet recorded."
          : "";
      const hiddenByFilters = exactMatches.every((row) => row.hidden);
      const filterHint = hiddenByFilters
        ? " (Hidden by active filters — click Reset filters to view in table.)"
        : "";
      titleEl.textContent = `Verified official ${algo} checksum`;
      detailEl.textContent = `Matched PS5 firmware ${first.dataset.version} (${kind}, built ${first.dataset.build})${partialNote}${filterHint}`;
    } else {
      verifyBanner.classList.add("verify-banner--miss");
      titleEl.textContent = `No matching official ${algo} checksum found`;
      detailEl.textContent =
        "This hash is not in the indexed catalog. Double-check your download for corruption or verify if it is a brand-new release not yet indexed.";
    }

    verifyBanner.appendChild(titleEl);
    verifyBanner.appendChild(detailEl);
  }

  function applyFilters() {
    const rawQuery = state.query.trim().toLowerCase();
    const compactQuery = rawQuery.replace(/\s+/g, "");
    const isHashQuery = SHA256_RE.test(compactQuery) || MD5_RE.test(compactQuery);
    const terms = rawQuery ? rawQuery.split(/\s+/).filter(Boolean) : [];

    let visibleCount = 0;
    const exactHashMatches = [];

    for (const row of rows) {
      const sha256 = row.dataset.sha256 || "";
      const md5 = row.dataset.md5 || "";
      const isExactHash = isHashQuery && (sha256 === compactQuery || md5 === compactQuery);

      if (isExactHash) {
        exactHashMatches.push(row);
      }
      row.classList.toggle("is-hash-match", isExactHash);

      const matchesSection = state.section === "all" || row.dataset.section === state.section;
      const matchesKind = state.kind === "all" || row.dataset.kind === state.kind;
      const matchesIncomplete = !state.onlyIncomplete || row.dataset.status !== "complete";

      let matchesQuery = true;
      if (isHashQuery) {
        matchesQuery = isExactHash;
      } else if (terms.length > 0) {
        const haystack = row.dataset.search || "";
        matchesQuery = terms.every((term) => haystack.includes(term));
      }

      const visible = matchesSection && matchesKind && matchesIncomplete && matchesQuery;
      row.hidden = !visible;
      if (visible) visibleCount += 1;
    }

    for (const section of sections) {
      const sectionRows = section.querySelectorAll(".fw-row:not([hidden])");
      const count = sectionRows.length;
      section.hidden = count === 0;
      const countBadge = section.querySelector("[data-section-count]");
      if (countBadge) {
        countBadge.textContent = `${count} ${count === 1 ? "image" : "images"}`;
      }
    }

    if (visibleCountEl) {
      visibleCountEl.textContent = `Showing ${visibleCount} of ${totalRows} images`;
    }

    const hasActiveFilter =
      Boolean(rawQuery) || state.kind !== "all" || state.onlyIncomplete || state.section !== "all";
    if (resetBtn) resetBtn.hidden = !hasActiveFilter;
    if (searchClear) searchClear.hidden = !rawQuery;
    if (searchKbd) searchKbd.hidden = Boolean(rawQuery);
    if (emptyState) emptyState.hidden = visibleCount > 0;

    setVerifyBanner(compactQuery, exactHashMatches);
  }

  function resetAllFilters() {
    state.query = "";
    state.kind = "all";
    state.onlyIncomplete = false;
    state.section = "all";

    if (searchInput) searchInput.value = "";
    kindButtons.forEach((btn) => {
      const active = btn.dataset.kindFilter === "all";
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    statusButtons.forEach((btn) => {
      btn.classList.remove("is-active");
      btn.setAttribute("aria-pressed", "false");
    });
    sectionButtons.forEach((btn) => {
      const active = btn.dataset.sectionFilter === "all";
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });

    applyFilters();
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      state.query = searchInput.value;
      applyFilters();
    });
  }

  if (searchClear && searchInput) {
    searchClear.addEventListener("click", () => {
      state.query = "";
      searchInput.value = "";
      applyFilters();
      searchInput.focus();
    });
  }

  kindButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.kind = btn.dataset.kindFilter || "all";
      kindButtons.forEach((other) => {
        const active = other === btn;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-pressed", String(active));
      });
      applyFilters();
    });
  });

  statusButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.onlyIncomplete = !state.onlyIncomplete;
      btn.classList.toggle("is-active", state.onlyIncomplete);
      btn.setAttribute("aria-pressed", String(state.onlyIncomplete));
      applyFilters();
    });
  });

  sectionButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.section = btn.dataset.sectionFilter || "all";
      sectionButtons.forEach((other) => {
        const active = other === btn;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-pressed", String(active));
      });
      applyFilters();
    });
  });

  if (resetBtn) resetBtn.addEventListener("click", resetAllFilters);
  if (emptyResetBtn) emptyResetBtn.addEventListener("click", resetAllFilters);

  // Press "/" to focus search input quickly
  document.addEventListener("keydown", (event) => {
    if (
      event.key === "/" &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      document.activeElement &&
      !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)
    ) {
      event.preventDefault();
      if (searchInput) searchInput.focus();
    } else if (event.key === "Escape" && document.activeElement === searchInput && state.query) {
      state.query = "";
      searchInput.value = "";
      applyFilters();
    }
  });
})();
