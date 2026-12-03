/* Hover a stock → a small card with its last 6 months of prices.
   Works on every quote card (.qcard), Deep Dive pick card (.pick-card) and stock
   tile on the Market Map. Data comes from /api/spark/<TICKER> (app.py), cached
   per ticker for the session. */
(function () {
  "use strict";
  const CARD_SEL = ".qcard, .pick-card";
  const W = 300;                     // popup width (matches .spark-pop in style.css)
  const CW = 268, CH = 96;           // chart size inside it
  const INTENT_MS = 220;             // hover this long before the first popup shows
  const SWITCH_MS = 70;              // ...then moving to a neighbour switches quickly
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const cache = new Map();           // TICKER -> Promise<data | null>
  let pop = null, cur = null;        // cur = {key, sym, el?, x?, y?}
  let showT = null, hideT = null, visible = false, pendingKey = null;
  // Market Map only: Alt (or the "6M chart" button) switches the chart part on and off;
  // off still shows a compact card with the name, price and change
  const MAP_PREF = "screener.mapSparkCharts";
  let mapCharts = true;
  try { mapCharts = localStorage.getItem(MAP_PREF) !== "off"; } catch (e) { /* private mode */ }

  const canHover = () => !window.matchMedia || window.matchMedia("(hover: hover)").matches;

  function load(sym) {
    if (!cache.has(sym)) {
      const p = fetch("/api/spark/" + encodeURIComponent(sym))
        .then(r => (r.ok ? r.json() : null))
        .catch(() => null)
        .then(d => {
          if (!d) setTimeout(() => cache.delete(sym), 60000);   // retry later
          return d;
        });
      cache.set(sym, p);
    }
    return cache.get(sym);
  }

  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const money = v => (v == null || !isFinite(v)) ? "—" :
    "$" + Number(v).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const pct = v => (v == null || !isFinite(v)) ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "%";
  const tone = v => (v == null || !isFinite(v) || Math.abs(v) < 0.005) ? "flat" : v > 0 ? "up" : "down";

  function ensurePop() {
    if (pop) return pop;
    pop = document.createElement("div");
    pop.className = "spark-pop";
    pop.id = "spark-pop";
    pop.setAttribute("role", "tooltip");
    pop.setAttribute("aria-hidden", "true");
    document.body.appendChild(pop);
    return pop;
  }

  // ── chart ──────────────────────────────────────────────────────────────────
  function chartSvg(d) {
    const c = d.c, n = c.length;
    const lo = d.lo, hi = d.hi, rng = (hi - lo) || 1;
    const padT = 6, padB = 6;
    const X = i => (i / (n - 1)) * CW;
    const Y = v => padT + (1 - (v - lo) / rng) * (CH - padT - padB);
    let line = "";
    for (let i = 0; i < n; i++) line += (i ? "L" : "M") + X(i).toFixed(1) + "," + Y(c[i]).toFixed(1);
    const area = line + `L${CW},${CH}L0,${CH}Z`;
    const t = tone(d.chg);
    // SVG presentation attributes can't use CSS variables; these mirror style.css
    const col = t === "down" ? "#d6334a" : t === "up" ? "#0a8754" : "#5b6479";
    const base = Y(d.first).toFixed(1);
    const ex = X(n - 1).toFixed(1), ey = Y(c[n - 1]).toFixed(1);
    const id = "sg" + Math.random().toString(36).slice(2, 8);
    // month ticks at each month's first trading day (skip one crowding the left edge)
    let ticks = "", lastM = -1;
    for (let i = 0; i < n; i++) {
      const m = +d.d[i].slice(5, 7) - 1;
      if (m !== lastM) {
        lastM = m;
        const x = X(i);
        if (i > 0 && x > 14 && x < CW - 14) {
          ticks += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="0" y2="${CH}" class="sp-gridline"/>` +
                   `<text x="${x.toFixed(1)}" y="${CH + 13}" text-anchor="middle" class="sp-tick">${MONTHS[m]}</text>`;
        }
      }
    }
    return `<svg width="${CW}" height="${CH + 16}" viewBox="0 0 ${CW} ${CH + 16}" aria-hidden="true">
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="${col}" stop-opacity="0.22"/>
        <stop offset="1" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
      ${ticks}
      <line x1="0" x2="${CW}" y1="${base}" y2="${base}" class="sp-base"/>
      <path d="${area}" fill="url(#${id})"/>
      <path d="${line}" fill="none" stroke="${col}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>
      <circle cx="${ex}" cy="${ey}" r="6" fill="${col}" opacity="0.18"/>
      <circle cx="${ex}" cy="${ey}" r="3" fill="${col}" stroke="#fff" stroke-width="1.5"/>
    </svg>`;
  }

  function render(meta, d, state) {
    const p = ensurePop();
    const price = meta.price || (d ? money(d.last) : "");
    const chg = d ? d.chg : null;
    const head = `
      <div class="sp-head">
        <div class="sp-id">
          <div class="sp-sym">${esc(cur.sym)}</div>
          <div class="sp-name" title="${esc(meta.name)}">${esc(meta.name || " ")}</div>
          ${meta.sub ? `<div class="sp-ind">${esc(meta.sub)}</div>` : ""}
        </div>
        <div class="sp-quote">
          <div class="sp-price">${esc(price)}</div>
          ${meta.periodChg != null
            ? `<div class="sp-sub"><span class="${tone(meta.periodChg)}">${pct(meta.periodChg)}</span> ${esc(meta.periodLabel || "")}</div>`
            : meta.chgText
            ? `<div class="sp-sub"><span class="${esc(meta.chgTone)}">${esc(meta.chgText)}</span> today</div>`
            : ""}
        </div>
      </div>`;
    let body;
    if (state === "compact") {
      body = "";
    } else if (state === "loading") {
      body = `<div class="sp-chart sp-skel"></div><div class="sp-stats sp-skel-row"><span></span><span></span><span></span></div>`;
    } else if (state === "error" || !d) {
      body = `<div class="sp-chart sp-empty">Price history unavailable</div>`;
    } else {
      const off = d.hi ? (d.last / d.hi - 1) * 100 : null;
      body = `
        <div class="sp-chart-head">
          <span class="sp-label">6-month price</span>
          <span class="chip chip-${tone(chg)}">${pct(chg)}</span>
        </div>
        <div class="sp-chart">${chartSvg(d)}</div>
        <div class="sp-stats">
          <div><span class="sp-k">6M high</span><span class="sp-v">${money(d.hi)}</span></div>
          <div><span class="sp-k">6M low</span><span class="sp-v">${money(d.lo)}</span></div>
          <div><span class="sp-k">Off high</span><span class="sp-v ${off != null && off < -0.005 ? "down" : ""}">${pct(off)}</span></div>
        </div>`;
    }
    const foot = (meta.footMeta || meta.footHint)
      ? `<div class="sp-foot"><span class="sp-foot-meta">${esc(meta.footMeta || "")}</span>` +
        (meta.footHint ? `<span class="sp-foot-hint">${esc(meta.footHint)}</span>` : "") + `</div>`
      : "";
    p.innerHTML = head + body + foot;
  }

  // ── placement ──────────────────────────────────────────────────────────────
  function place() {
    if (!pop || !cur) return;
    const vw = document.documentElement.clientWidth, vh = window.innerHeight;
    const h = pop.offsetHeight, m = 10, gap = 12;
    const nav = document.querySelector(".app-tabs");
    const topMin = Math.max(m, nav ? nav.getBoundingClientRect().bottom + 6 : m);
    let left, top, side;
    if (cur.el) {
      const r = cur.el.getBoundingClientRect();
      if (r.right + gap + W <= vw - m) { left = r.right + gap; side = "right"; }
      else if (r.left - gap - W >= m) { left = r.left - gap - W; side = "left"; }
      else {                                   // narrow screens: above/below the card
        left = Math.min(Math.max(m, r.left + r.width / 2 - W / 2), vw - W - m);
        top = r.bottom + gap + h <= vh - m ? r.bottom + gap : r.top - gap - h;
        side = top > r.top ? "below" : "above";
      }
      if (top === undefined) top = Math.min(Math.max(topMin, r.top + r.height / 2 - h / 2), vh - h - m);
    } else {                                   // map tiles: follow the pointer
      left = cur.x + 18; side = "right";
      if (left + W > vw - m) { left = cur.x - 18 - W; side = "left"; }
      top = Math.min(Math.max(topMin, cur.y - h / 2), vh - h - m);
    }
    pop.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
    pop.dataset.side = side;
  }

  // ── show / hide ────────────────────────────────────────────────────────────
  function show(target) {
    clearTimeout(hideT);
    cur = target;
    const key = target.key;
    if (target.compact) {
      render(target.meta, null, "compact");
      place();
      if (!visible) {
        visible = true;
        pop.classList.add("is-open");
        pop.setAttribute("aria-hidden", "false");
      }
      return;
    }
    render(target.meta, null, "loading");
    load(target.sym).then(d => {
      if (!cur || cur.key !== key) return;    // the pointer moved on
      render(target.meta, d, d ? "ok" : "error");
      place();
    });
    place();
    if (!visible) {
      visible = true;
      pop.classList.add("is-open");
      pop.setAttribute("aria-hidden", "false");
    }
  }

  function hide(now) {
    clearTimeout(showT);
    clearTimeout(hideT);
    pendingKey = null;
    const go = () => {
      cur = null;
      visible = false;
      if (pop) { pop.classList.remove("is-open"); pop.setAttribute("aria-hidden", "true"); }
    };
    if (now) go(); else hideT = setTimeout(go, 90);
  }

  function request(target) {
    clearTimeout(hideT);
    if (cur && cur.key === target.key && !!cur.compact === !!target.compact) {
      clearTimeout(showT); pendingKey = null; cur = Object.assign(cur, target); place(); return;
    }
    if (pendingKey === target.key) return;     // already waiting on this one
    clearTimeout(showT);
    pendingKey = target.key;
    if (!target.compact) load(target.sym);     // start fetching during the hover-intent wait
    showT = setTimeout(() => { pendingKey = null; show(target); }, visible ? SWITCH_MS : INTENT_MS);
  }

  // ── quote cards & pick cards ───────────────────────────────────────────────
  function cardTarget(card) {
    let sym = "";
    try { sym = JSON.parse(card.id).ticker || ""; } catch (e) { /* not a pattern id */ }
    if (!sym) {
      const s = card.querySelector(".qcard-sym");
      sym = s ? s.textContent.trim() : "";
    }
    if (!sym) return null;
    const txt = sel => { const n = card.querySelector(sel); return n ? n.textContent.trim() : ""; };
    // every quote card's chip is the 1-day change (app.py: change=rec["1D %"])
    const chip = card.querySelector(".qcard-pricerow .chip");
    const chgText = chip ? chip.textContent.trim() : "";
    const chgTone = !chip ? "" : chip.classList.contains("chip-up") ? "up"
      : chip.classList.contains("chip-down") ? "down" : "flat";
    return {
      key: "card:" + card.id + ":" + sym, sym: sym.toUpperCase(), el: card,
      meta: {name: txt(".qcard-name"), price: txt(".qcard-price"),
             chgText: chgText && chgText !== "—" ? chgText : "", chgTone},
    };
  }

  document.addEventListener("mouseover", e => {
    if (!canHover()) return;
    const card = e.target instanceof Element ? e.target.closest(CARD_SEL) : null;
    if (card) {
      const t = cardTarget(card);
      if (t) request(t);
    } else if (cur && cur.el) {
      hide(false);
    } else if ((cur || pendingKey) && !(e.target instanceof Element && e.target.closest("#graph-map"))) {
      hide(false);              // a fast flick off the map can skip Plotly's unhover
    } else if (pendingKey && pendingKey.startsWith("card:")) {
      clearTimeout(showT);
      pendingKey = null;
    }
  });
  document.documentElement.addEventListener("mouseleave", () => hide(true));   // pointer left the window

  // keyboard users get the same card on focus
  document.addEventListener("focusin", e => {
    const card = e.target instanceof Element && e.target.matches(CARD_SEL) ? e.target : null;
    if (card && card.matches(":focus-visible")) { const t = cardTarget(card); if (t) show(t); }
  });
  document.addEventListener("focusout", e => {
    if (cur && cur.el && e.target === cur.el) hide(true);
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape") hide(true); });
  // the card moves on scroll; hide rather than chase it
  window.addEventListener("scroll", () => { if (visible) hide(true); }, {passive: true, capture: true});
  window.addEventListener("blur", () => hide(true));

  // Dash re-renders the card list on click (selection); re-anchor to the new node
  setInterval(() => {
    if (!visible || !cur || !cur.el || cur.el.isConnected) return;
    const again = cur.el.id && document.getElementById(cur.el.id);
    if (again) cur.el = again; else hide(true);
  }, 250);

  // ── Market Map tiles (Plotly treemap) ───────────────────────────────────────
  function hookMap() {
    const gd = document.querySelector("#graph-map .js-plotly-plot");
    if (!gd || !gd.on || gd.__sparkHooked) return;
    gd.__sparkHooked = true;
    const host = document.getElementById("graph-map");
    gd.on("plotly_hover", ev => {
      const pt = ev && ev.points && ev.points[0];
      const id = pt && String(pt.id || "");
      if (!id.startsWith("T|") || !canHover()) {
        host.classList.remove("is-tile-hover");
        if (cur && !cur.el) hide(false);
        return;
      }
      host.classList.add("is-tile-hover");
      let m = {};
      try { m = JSON.parse(pt.customdata || "{}"); } catch (e) { /* keep defaults */ }
      const me = ev.event || {};
      const cap = m.cap ? m.cap + " market cap" : "";
      request({
        key: "map:" + id, sym: id.slice(2), x: me.clientX || 0, y: me.clientY || 0, compact: !mapCharts,
        meta: {name: m.n || "", price: m.p || "", periodChg: m.c, periodLabel: m.per || "",
               sub: m.ind || "", footMeta: cap, footHint: "Click for Deep Dive →"},
      });
    });
    gd.on("plotly_unhover", () => {
      host.classList.remove("is-tile-hover");
      if (cur && !cur.el) hide(false);
    });
    gd.addEventListener("mousemove", e => {
      if (cur && !cur.el) { cur.x = e.clientX; cur.y = e.clientY; place(); }
    });
    gd.addEventListener("mouseleave", () => {
      host.classList.remove("is-tile-hover");
      if (cur && !cur.el) hide(true);
    });
    gd.addEventListener("click", () => { if (cur && !cur.el) hide(true); });
  }
  // ── Alt / "6M chart" toggle (Market Map) ─────────────────────────────────────
  const mapOpen = () => { const g = document.getElementById("graph-map"); return !!(g && g.getClientRects().length); };
  function syncToggle() {
    const b = document.getElementById("btn-map-spark");
    if (!b) return;
    b.classList.toggle("is-on", mapCharts);
    b.setAttribute("aria-pressed", String(mapCharts));
  }
  let toastT = null;
  function toast(msg) {
    let t = document.getElementById("map-toast");
    if (!t) {
      t = document.createElement("div");
      t.id = "map-toast";
      t.className = "map-toast";
      t.setAttribute("role", "status");
      document.body.appendChild(t);
    }
    t.innerHTML = msg;
    t.classList.add("is-open");
    clearTimeout(toastT);
    toastT = setTimeout(() => t.classList.remove("is-open"), 1700);
  }
  function toggleMapCharts() {
    mapCharts = !mapCharts;
    try { localStorage.setItem(MAP_PREF, mapCharts ? "on" : "off"); } catch (e) { /* private mode */ }
    syncToggle();
    toast(mapCharts ? "6-month chart <b>on</b> · <kbd>Alt</kbd> to hide"
                    : "6-month chart <b>off</b> · <kbd>Alt</kbd> to show");
    if (visible && cur && !cur.el) show(Object.assign({}, cur, {compact: !mapCharts}));   // redraw in place
  }
  // a clean tap of Alt toggles; Alt used with another key (Alt+Tab, Alt+←) does not.
  // preventDefault keeps the browser from moving focus to its menu on the Alt release
  let altDown = false, altCombo = false;
  document.addEventListener("keydown", e => {
    if (e.key === "Alt") {
      if (!e.repeat) { altDown = true; altCombo = false; }
      if (mapOpen()) e.preventDefault();
    } else if (altDown) {
      altCombo = true;
    }
  }, true);
  document.addEventListener("keyup", e => {
    if (e.key !== "Alt") return;
    const clean = altDown && !altCombo;
    altDown = false;
    if (!mapOpen()) return;
    e.preventDefault();
    if (clean) toggleMapCharts();
  }, true);
  window.addEventListener("blur", () => { altDown = false; });
  document.addEventListener("click", e => {
    if (e.target instanceof Element && e.target.closest("#btn-map-spark")) toggleMapCharts();
  });

  // the map graph mounts each time its tab opens; hook it and sync the toggle
  setInterval(() => { hookMap(); syncToggle(); }, 500);
})();
