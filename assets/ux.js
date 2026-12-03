/* Small client-side UX helpers. Dash loads every .js file in assets/ automatically. */
(function () {
  "use strict";
  const root = document.documentElement;

  // ── Busy bar: thin animated bar at the top while any Dash callback is running ──
  // (replaces the browser-tab "Updating..." title; app.py sets update_title=None)
  let pending = 0, showTimer = null;
  function ensureBar() {
    if (!document.getElementById("busy-bar") && document.body) {
      const b = document.createElement("div");
      b.id = "busy-bar";
      b.setAttribute("aria-hidden", "true");
      document.body.appendChild(b);
    }
  }
  function sync() {
    clearTimeout(showTimer);
    if (pending > 0) {
      // fast callbacks (<180ms) never flash the bar
      showTimer = setTimeout(() => { ensureBar(); root.classList.add("is-busy"); }, 180);
    } else {
      root.classList.remove("is-busy");
    }
  }
  const origFetch = window.fetch;
  window.fetch = function (input) {
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if (url.indexOf("_dash-update-component") === -1) return origFetch.apply(this, arguments);
    pending++; sync();
    return origFetch.apply(this, arguments).finally(() => { pending = Math.max(0, pending - 1); sync(); });
  };

  // ── Deep Dive scroll intent: an explicit pick scrolls the company into view ──
  // (read by a clientside callback in app.py when the company's data arrives)
  const DIVE_PICKERS = ".pick-card, .mover-row, #btn-dive-go, #graph-map";
  document.addEventListener("click", (e) => {
    if (e.target instanceof Element && e.target.closest(DIVE_PICKERS)) window.__wantDiveScroll = Date.now();
  }, true);

  const isTyping = (el) => el instanceof HTMLElement &&
    (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName));
  const tabs = () => Array.from(document.querySelectorAll(".nav-tab"));
  const help = () => document.getElementById("kbd-help");
  const toggleHelp = (show) => {
    const h = help();
    if (h) h.classList.toggle("hidden", show === undefined ? !h.classList.contains("hidden") : !show);
  };

  document.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    const t = e.target;

    // Ctrl/Cmd+K or "/" focuses the global ticker search from anywhere
    if (((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") || (e.key === "/" && !isTyping(t))) {
      const s = document.getElementById("global-search");
      if (s) { e.preventDefault(); s.focus(); s.select(); toggleHelp(false); }
      return;
    }
    if (e.key === "Escape") {
      toggleHelp(false);
      if (t instanceof HTMLElement && t.id === "global-search") t.blur();
      return;
    }

    // Enter inside a [data-enter="button-id"] container clicks that button
    if (e.key === "Enter" && t instanceof HTMLInputElement) {
      if (t.id === "global-search" || t.id === "dive-input") window.__wantDiveScroll = Date.now();
      const host = t.closest("[data-enter]");
      const btn = host && document.getElementById(host.getAttribute("data-enter"));
      if (btn) {
        e.preventDefault();
        setTimeout(() => btn.click(), 0);     // let Dash commit the typed value first
      }
      return;
    }

    // Enter / Space on a focusable card (role="button" div) activates it like a button
    if ((e.key === "Enter" || e.key === " ") && t instanceof HTMLElement
        && t.getAttribute("role") === "button" && t.tagName !== "BUTTON") {
      e.preventDefault();
      t.click();
      return;
    }

    if (isTyping(t) || e.ctrlKey || e.metaKey || e.altKey) return;
    // [ and ] step through the tabs; ? shows the shortcut list
    if (e.key === "[" || e.key === "]") {
      const all = tabs(), i = all.findIndex(x => x.classList.contains("nav-tab--selected"));
      const next = all[(i + (e.key === "]" ? 1 : -1) + all.length) % all.length];
      if (next) { e.preventDefault(); next.click(); }
    } else if (e.key === "?") {
      e.preventDefault(); toggleHelp();
    }
  });

  // A search suggestion picked from the list opens straight away (no extra Enter)
  document.addEventListener("input", (e) => {
    const s = e.target;
    if (!(s instanceof HTMLInputElement) || s.id !== "global-search") return;
    if (e.inputType === "insertReplacementText" || e.inputType === undefined) {
      const v = s.value.trim().toUpperCase();
      const known = s.list && Array.from(s.list.options).some(o => o.value === v);
      if (known) {
        window.__wantDiveScroll = Date.now();
        setTimeout(() => ["keydown", "keypress", "keyup"].forEach(type =>
          s.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true}))), 0);
      }
    }
  });

  // Keep the selected tab visible in the (scrollable) tab strip on small screens
  const observer = new MutationObserver(() => {
    const sel = document.querySelector(".nav-tab--selected");
    if (sel && sel !== observer.last) {
      observer.last = sel;
      sel.scrollIntoView({block: "nearest", inline: "nearest", behavior: "smooth"});
    }
  });
  const watchTabs = () => {
    const bar = document.querySelector(".app-tabs");
    if (bar) observer.observe(bar, {subtree: true, attributes: true, attributeFilter: ["class"]});
    else setTimeout(watchTabs, 300);
  };
  watchTabs();

  // clicking outside the help card closes it
  document.addEventListener("click", (e) => {
    const h = help();
    if (h && !h.classList.contains("hidden") && !h.contains(e.target)) toggleHelp(false);
  });
})();
