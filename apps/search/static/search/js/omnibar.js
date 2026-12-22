/* SmallStack omnibar — Ctrl+K / Cmd+K opens, debounced fetch, keyboard nav.
 *
 * Single global controller hooked onto window.__smallstackOmnibar so the
 * button onclick handlers can reach it without module gymnastics. ~150
 * lines of vanilla JS, no framework. */
(function () {
  const OMNIBAR_URL = "/smallstack/search/omnibar/";
  const DEBOUNCE_MS = 200;

  function init() {
    const overlay = document.getElementById("search-omnibar");
    const input = document.getElementById("omnibar-input");
    const results = document.getElementById("omnibar-results");
    const fullpageLink = document.getElementById("omnibar-fullpage-link");

    if (!overlay || !input || !results) return;

    let debounceTimer = null;
    let activeIndex = -1;

    let releaseTrap = null;

    // The overlay's stylesheet (omnibar.css) isn't render-blocking: it loads once the
    // page has, or when the overlay first opens if that's sooner, and the overlay shows
    // once it's there (PX-4). A failed load is asked again on the next open.
    let cssReady = null;
    function loadCss() {
      if (cssReady) return cssReady;
      const href = overlay.dataset.css;
      if (!href || document.querySelector('link[href="' + href + '"]')) return (cssReady = Promise.resolve());
      cssReady = new Promise((done) => {
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = href;
        link.onload = done;
        link.onerror = () => { link.remove(); cssReady = null; done(); };
        document.head.appendChild(link);
      });
      return cssReady;
    }
    if (document.readyState === "complete") loadCss();
    else window.addEventListener("load", loadCss);

    // An open waiting for the sheet is a promise, not a fact: Escape, Ctrl+K again or
    // close() while it waits takes it back, so the overlay doesn't open (and take the
    // focus) later on its own (G4-4). Each open() has a token that close() outdates.
    let opening = 0;
    let waiting = false;
    function open() {
      const mine = ++opening;
      waiting = true;
      loadCss().then(() => {
        if (mine !== opening) return;
        waiting = false;
        show();
      });
    }

    function show() {
      if (!overlay.hidden) return;
      overlay.hidden = false;
      requestAnimationFrame(() => input.focus());
      // If the input is empty, show the discoverability panel.
      if (!input.value.trim()) renderSourcesPanel();
      // Confine keyboard focus to the dialog while it's open (a11y).
      const dialog = overlay.querySelector('[role="dialog"]') || overlay;
      if (window.SmallStack && window.SmallStack.trapFocus) {
        releaseTrap = window.SmallStack.trapFocus(dialog);
      }
    }

    function close() {
      opening += 1;
      waiting = false;
      overlay.hidden = true;
      input.value = "";
      results.innerHTML = "";
      activeIndex = -1;
      if (releaseTrap) { releaseTrap(); releaseTrap = null; }
    }

    function navigate(hit) {
      if (hit && hit.url) {
        window.location.href = hit.url;
      }
    }

    function renderResults(items, query) {
      activeIndex = -1;
      if (!items.length) {
        results.innerHTML = `<div class="omnibar-empty">No matches for "${escapeHtml(query)}".</div>`;
        if (fullpageLink) {
          fullpageLink.href = `/smallstack/search/?q=${encodeURIComponent(query)}`;
        }
        return;
      }
      const rows = items.map((hit, i) => `
        <a href="${hit.url || '#'}"
           class="omnibar-row"
           data-index="${i}"
           data-url="${hit.url || ''}">
          <div class="omnibar-row-main">
            <span class="omnibar-row-title">${escapeHtml(hit.display)}</span>
            <span class="omnibar-row-model">${escapeHtml(hit.model_verbose)}</span>
          </div>
          ${hit.snippet || hit.subtitle ? `
            <div class="omnibar-row-snippet">${escapeHtml(hit.snippet || hit.subtitle)}</div>
          ` : ""}
        </a>
      `).join("");
      results.innerHTML = rows;
      if (fullpageLink) {
        fullpageLink.href = `/smallstack/search/?q=${encodeURIComponent(query)}`;
      }
    }

    function setActive(index) {
      const rows = results.querySelectorAll(".omnibar-row");
      rows.forEach(r => r.classList.remove("active"));
      if (index < 0 || index >= rows.length) {
        activeIndex = -1;
        return;
      }
      activeIndex = index;
      rows[index].classList.add("active");
      rows[index].scrollIntoView({ block: "nearest" });
    }

    async function fetchResults(q) {
      if (!q) {
        renderSourcesPanel();
        return;
      }
      try {
        const resp = await fetch(`${OMNIBAR_URL}?q=${encodeURIComponent(q)}&limit=8`, {
          headers: { Accept: "application/json" },
        });
        if (!resp.ok) {
          results.innerHTML = `<div class="omnibar-empty">Search error (${resp.status}).</div>`;
          return;
        }
        const data = await resp.json();
        renderResults(data.results || [], q);
      } catch (err) {
        results.innerHTML = `<div class="omnibar-empty">Search failed: ${err.message}</div>`;
      }
    }

    let sourcesCache = null;

    async function renderSourcesPanel() {
      // Cache for the session — sources rarely change between opens.
      if (!sourcesCache) {
        try {
          const resp = await fetch(`${OMNIBAR_URL}?q=`, {
            headers: { Accept: "application/json" },
          });
          if (resp.ok) {
            const data = await resp.json();
            sourcesCache = data.sources || [];
          }
        } catch (err) {
          // Silent — fall through to the static empty message
        }
      }

      if (!sourcesCache || sourcesCache.length === 0) {
        results.innerHTML = `
          <div class="omnibar-empty">
            Type to begin searching.
            <span class="empty-coda">Indexed sources will appear when models opt in.</span>
          </div>
        `;
        return;
      }

      const sourceRows = sourcesCache.map(src => {
        const kind = src.kind === "help" ? "DOC" : "MODEL";
        const count = src.count ? ` · ${src.count} articles` : "";
        const examples = (src.examples || []).slice(0, 3).map(ex => `
          <button type="button" class="omnibar-example" data-query="${escapeHtml(ex)}">${escapeHtml(ex)}</button>
        `).join("");
        const fields = (src.fields || []).slice(0, 4).map(f => `<code>${escapeHtml(f)}</code>`).join(" ");
        return `
          <div class="omnibar-source">
            <div class="omnibar-source-head">
              <span class="omnibar-source-kind">${kind}</span>
              <span class="omnibar-source-title">${escapeHtml(src.label)}${count}</span>
            </div>
            <div class="omnibar-source-fields">${fields}</div>
            ${examples ? `<div class="omnibar-source-examples">${examples}</div>` : ""}
          </div>
        `;
      }).join("");

      results.innerHTML = `
        <div class="omnibar-discovery">
          <div class="omnibar-discovery-head">
            <span class="dot" aria-hidden="true"></span>
            <span>Searching across ${sourcesCache.length} source${sourcesCache.length === 1 ? "" : "s"}</span>
          </div>
          ${sourceRows}
          <div class="omnibar-discovery-foot">
            <span>Syntax:</span>
            <code>acme support</code>
            <code>"customer support"</code>
            <code>refund*</code>
            <code>api -slow</code>
          </div>
        </div>
      `;

      // Click an example pill → fill the input and fetch.
      results.querySelectorAll(".omnibar-example").forEach(btn => {
        btn.addEventListener("click", () => {
          const q = btn.dataset.query;
          input.value = q;
          input.focus();
          fetchResults(q);
        });
      });
    }

    input.addEventListener("input", () => {
      clearTimeout(debounceTimer);
      const q = input.value.trim();
      debounceTimer = setTimeout(() => fetchResults(q), DEBOUNCE_MS);
    });

    input.addEventListener("keydown", e => {
      const rows = results.querySelectorAll(".omnibar-row");
      if (e.key === "Escape") {
        e.preventDefault();
        close();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActive(Math.min(activeIndex + 1, rows.length - 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActive(Math.max(activeIndex - 1, -1));
      } else if (e.key === "Enter") {
        const row = rows[activeIndex];
        if (row && row.dataset.url) {
          e.preventDefault();
          window.location.href = row.dataset.url;
        }
        // Otherwise let Enter submit the implicit form (no-op here)
      }
    });

    // Click outside the modal closes.
    overlay.addEventListener("click", e => {
      if (e.target === overlay) close();
    });

    // Global keyboard shortcut.
    document.addEventListener("keydown", e => {
      const isModK = (e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K");
      if (isModK) {
        e.preventDefault();
        if (overlay.hidden && !waiting) open();
        else close();
      } else if (e.key === "Escape" && waiting) {
        close();
      }
    });

    window.__smallstackOmnibar = { open, close };
    // The topbar search button opens it declaratively (data-ss-action="openOmnibar").
    window.SmallStack = window.SmallStack || {};
    window.SmallStack.actions = Object.assign(window.SmallStack.actions || {}, { openOmnibar: open });
  }

  function escapeHtml(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
