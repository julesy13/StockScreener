/* Motion layer: the "spread out" feel of the Market Map's zoom, used across the app.
   - switching tabs: the page's blocks spread out from the middle of the page
   - a new set of cards (screener run, sector/theme pick, refresh): the cards fan out
     from the middle of their grid, nearest first
   - picking / un-picking a card: a short press-and-release pop
   - compare financials: columns slide aside as picks are added or removed and the
     new company's column slides in
   - Deep Dive: a new company's panels spread in
   - the tab underline glides to the selected tab
   Uses the Web Animations API on transform/opacity only (no layout work), skips
   anything off screen, and turns itself off for "reduce motion". */
(function () {
  "use strict";
  const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
  const still = () => !!(reduce && reduce.matches) || !Element.prototype.animate;
  // a smooth ease-out: the motion stays visible for most of the duration (a steeper
  // curve finishes 80% of the move in the first frames and reads as a blink)
  const EASE = "cubic-bezier(.25, .75, .3, 1)";

  const GRIDS = [".card-grid", ".grid-indices", ".theme-grid", ".picks-grid", ".kpi-row", ".pulse-row"];
  const WRAPS = ["explore", "grid-2", "grid-charts", "dive-grid", "learn-grid", "brief", "filter-layout",
                 "dive-main", "dive-side", "learn-main", "learn-side", "brief-main", "brief-side"];
  const CARDS = ".qcard, .theme-tile, .pick-card";

  const content = () => document.querySelector(".app-content");
  const visible = el => el.getClientRects().length > 0;

  // ── the spread ─────────────────────────────────────────────────────────────
  // items start pulled toward a common centre (and, for cards, a little smaller),
  // then fly out to where they belong; the ones nearest the centre go first
  function spread(items, {pull, scale = 1, lift = 0, duration, stagger, origin}) {
    if (still()) return;
    const vh = window.innerHeight;
    const rects = items.map(el => el.getBoundingClientRect());
    const live = items.map((el, i) => [el, rects[i]])
                      .filter(([, r]) => r.width && r.bottom > -40 && r.top < vh + 40);
    if (!live.length) return;
    let cx, cy;
    if (origin) { cx = origin.x; cy = origin.y; }
    else {
      const l = Math.min(...live.map(([, r]) => r.left)), rt = Math.max(...live.map(([, r]) => r.right));
      const t = Math.min(...live.map(([, r]) => r.top)), b = Math.max(...live.map(([, r]) => Math.min(r.bottom, vh)));
      cx = (l + rt) / 2; cy = (t + b) / 2;
    }
    const d = live.map(([, r]) => Math.hypot(r.left + r.width / 2 - cx, r.top + r.height / 2 - cy));
    const maxD = Math.max(1, ...d);
    live.forEach(([el, r], i) => {
      const dx = (cx - (r.left + r.width / 2)) * pull;
      const dy = (cy - (r.top + r.height / 2)) * pull + lift;
      el.animate([
        {transform: `translate(${dx.toFixed(1)}px, ${dy.toFixed(1)}px) scale(${scale})`, opacity: 0},
        {opacity: 1, offset: 0.35},                     // fade in early, keep travelling
        {transform: "none", opacity: 1},
      ], {duration, delay: (d[i] / maxD) * stagger, easing: EASE, fill: "backwards"});
    });
  }

  // ── pages ──────────────────────────────────────────────────────────────────
  function pageBlocks() {
    const root = content() && content().firstElementChild;
    if (!root) return [];
    const out = [];
    const visit = (el, depth) => {
      for (const c of el.children) {
        if (!visible(c) || GRIDS.some(g => c.matches(g))) continue;   // grids spread on their own
        if (depth < 3 && WRAPS.some(w => c.classList.contains(w))) visit(c, depth + 1);
        else out.push(c);
      }
    };
    visit(root, 0);
    return out;
  }

  function animatePage() {
    // blocks: translate + fade only — scaling a Plotly chart's box while it sizes itself
    // would make it draw at the wrong size
    spread(pageBlocks(), {pull: 0.14, lift: 18, duration: 720, stagger: 180});
    checkGrids(true);
    moveInk();
  }

  // ── card grids ─────────────────────────────────────────────────────────────
  const sigs = new WeakMap();
  const KEY_SEL = '[class*="name"], [class*="sym"], [class*="label"], [class*="title"]';
  const realItems = grid => [...grid.children].filter(c =>
    !c.classList.contains("empty") && c.childElementCount > 0 && visible(c));
  const sigOf = grid => realItems(grid).map(c =>
    c.id || ((c.querySelector(KEY_SEL) || c).textContent || "").trim().slice(0, 24)).join("|");

  function checkGrids(force) {
    const host = content();
    if (!host) return;
    host.querySelectorAll(GRIDS.join(",")).forEach(grid => {
      const s = sigOf(grid), prev = sigs.get(grid);
      sigs.set(grid, s);
      if (!s) return;                                  // placeholders / empty state only
      if (s === prev && !force) return;                // same cards, e.g. a selection change
      const now = performance.now();
      if (now - (grid.__fvSpreadAt || 0) < 450) return; // already fanned out for this render
      grid.__fvSpreadAt = now;
      spread(realItems(grid), {pull: 0.42, scale: 0.8, duration: 760, stagger: 240});
    });
  }

  // ── picking a card ─────────────────────────────────────────────────────────
  function pop(el) {
    // skip while the card is still fanning out; the card's own CSS colour/shadow
    // transitions (CSSTransition) start at this moment too and must not count
    const busy = el.getAnimations().some(a => !(window.CSSTransition && a instanceof CSSTransition));
    if (still() || busy) return;
    el.animate([{transform: "scale(.965)"}, {transform: "scale(1.018)", offset: 0.55}, {transform: "none"}],
               {duration: 300, easing: "ease-out"});
  }

  // ── compare financials: FLIP the columns ───────────────────────────────────
  const flips = new WeakMap();      // snapshot host -> {sig, map: fk -> x}
  function flipCompare() {
    const host = content();
    if (!host) return;
    host.querySelectorAll('[id$="snapshot"]').forEach(h => {
      const table = h.querySelector(".cmpx");
      const prev = flips.get(h);
      if (!table) { flips.delete(h); return; }
      const cells = [...table.querySelectorAll("[data-fk]")];
      const sig = cells.map(c => c.dataset.fk).join(",") + "#" + table.childElementCount;
      if (prev && prev.sig === sig) return;
      const hb = h.getBoundingClientRect();
      const now = new Map(cells.map(c => [c.dataset.fk, {el: c, x: c.getBoundingClientRect().left - hb.left}]));
      if (!still()) {
        if (!prev) {
          // the table just appeared: rows cascade in top to bottom
          [...table.children].forEach((c, i) => c.animate(
            [{opacity: 0, transform: "translateY(5px)"}, {opacity: 1, transform: "none"}],
            {duration: 380, delay: Math.min(i, 60) * 4, easing: EASE, fill: "backwards"}));
        } else {
          const had = new Set([...prev.map.keys()].map(k => k.split("|")[0]));
          let row = 0;
          now.forEach((v, k) => {
            const old = prev.map.get(k);
            if (old !== undefined) {
              const dx = old - v.x;
              if (Math.abs(dx) > 1) v.el.animate([{transform: `translateX(${dx.toFixed(1)}px)`}, {transform: "none"}],
                                                {duration: 460, easing: EASE});
            } else if (!had.has(k.split("|")[0])) {
              v.el.animate([{opacity: 0, transform: "translateX(18px)"}, {opacity: 1, transform: "none"}],
                           {duration: 420, delay: 60 + (row++) * 12, easing: EASE, fill: "backwards"});
            }
          });
        }
      }
      flips.set(h, {sig, map: new Map([...now].map(([k, v]) => [k, v.x]))});
    });
  }

  // ── Deep Dive: a new company ───────────────────────────────────────────────
  let diveSym = null;
  function checkDive() {
    const s = document.querySelector("#dive-header .dive-sym");
    const sym = s ? s.textContent.trim() : null;
    if (!sym || sym === diveSym) return;
    const first = diveSym === null;
    diveSym = sym;
    if (first) return;                                 // the page transition covers the first one
    const items = [document.querySelector(".dive-header-inner"),
                   ...document.querySelectorAll(".dive-main > .panel, .dive-side > .panel")].filter(Boolean);
    spread(items, {pull: 0.12, lift: 14, duration: 680, stagger: 160});
  }

  // ── tab underline ──────────────────────────────────────────────────────────
  let ink = null;
  function moveInk() {
    const bar = document.querySelector(".app-tabs");
    const sel = bar && bar.querySelector(".nav-tab--selected");
    if (!sel) return;
    if (!ink || !bar.contains(ink)) {
      ink = document.createElement("div");
      ink.className = "nav-ink";
      ink.setAttribute("aria-hidden", "true");
      bar.appendChild(ink);
      bar.classList.add("has-ink");
      ink.style.transition = "none";               // first placement: no glide from the left edge
      requestAnimationFrame(() => requestAnimationFrame(() => { ink.style.transition = ""; }));
    }
    ink.style.width = sel.offsetWidth + "px";
    ink.style.transform = `translateX(${sel.offsetLeft}px)`;
  }

  // ── wiring ─────────────────────────────────────────────────────────────────
  let lastTab = null, queued = false;
  const tabName = () => {
    const s = document.querySelector(".nav-tab--selected");
    return s ? s.textContent.trim() : null;
  };
  function afterRender(fn) { requestAnimationFrame(() => requestAnimationFrame(fn)); }

  function onTabMaybeChanged() {
    const t = tabName();
    if (!t || t === lastTab) return;
    lastTab = t;
    moveInk();
    afterRender(animatePage);
  }

  function schedule() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; checkGrids(false); flipCompare(); checkDive(); });
  }

  function init() {
    const host = content(), bar = document.querySelector(".app-tabs");
    if (!host || !bar || !host.firstElementChild) { setTimeout(init, 150); return; }
    new MutationObserver(onTabMaybeChanged).observe(bar, {subtree: true, attributes: true, attributeFilter: ["class"]});
    // React patches cards in place when a list changes (new ids and text on the same
    // nodes), so ids and text count as "the content changed", not just added nodes
    new MutationObserver(records => {
      let changed = false;
      for (const r of records) {
        const el = r.target instanceof Element ? r.target : r.target.parentElement;
        if (!el || el.closest(".js-plotly-plot")) continue;
        if (r.type === "attributes" && r.attributeName === "class") {
          if (el.matches(CARDS)) {
            const was = /\bis-selected\b/.test(r.oldValue || ""), is = el.classList.contains("is-selected");
            if (was !== is) pop(el);
          }
        } else {
          changed = true;
        }
      }
      if (changed) schedule();
    }).observe(host, {subtree: true, childList: true, characterData: true, attributes: true,
                      attributeFilter: ["class", "id"], attributeOldValue: true});
    window.addEventListener("resize", moveInk);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveInk);
    onTabMaybeChanged();
  }
  init();
})();
