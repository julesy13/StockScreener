/* FinViz-style finishing for the Market Map treemap — things Plotly can't do itself:
   - sector and industry headers sit left-aligned at full size and are cut with "…"
     when they don't fit (Plotly centres them and shrinks them to ~9px)
   - stock tiles too small for readable text show none, like FinViz
   - the stock tile under the pointer brightens slightly (CSS: .fv-leaf:hover)
   Runs after every Plotly draw, zoom and data refresh. */
(function () {
  "use strict";
  const PAD_T = 17;            // header strip height; keep in sync with MAP_PAD_T in app.py
  const MIN_TILE_FONT = 5.5;   // px: the % line (the base font; ticker is 1.3-1.8x) below this → no text
  const CAP = 0.36;            // half of Inter's cap height (0.727em), to centre capitals

  const scaleOf = tr => {
    const m = /scale\(([-\d.e]+)/.exec(tr || "");
    return m ? parseFloat(m[1]) : 1;
  };

  function fit(t, label, avail) {
    t.textContent = label;
    if (t.getComputedTextLength() <= avail) return;
    let lo = 0, hi = label.length - 1;
    while (lo < hi) {                       // longest prefix that fits with an ellipsis
      const mid = (lo + hi + 1) >> 1;
      t.textContent = label.slice(0, mid).trimEnd() + "…";
      if (t.getComputedTextLength() <= avail) lo = mid; else hi = mid - 1;
    }
    t.textContent = lo >= 3 ? label.slice(0, lo).trimEnd() + "…" : "";
  }

  function polish(gd) {
    gd.querySelectorAll("g.slice").forEach(g => {
      const d = g.__data__;
      const t = g.querySelector("text.slicetext");
      const p = g.querySelector("path.surface");
      if (!d || !t || !p) return;
      const tr = t.getAttribute("transform") || "";
      if (t.__fvSet === tr) return;         // ours, and Plotly hasn't touched it since
      const fs = parseFloat(t.style.fontSize) || 10;
      if (d.children && d.children.length) {
        g.classList.remove("fv-leaf");
        const label = String((d.data && d.data.data && d.data.data.label) || "");
        const b = p.getBBox();
        if (!label || b.width < 30 || b.height < PAD_T + 6) {
          t.style.display = "none";
          t.__fvSet = tr;
          return;
        }
        t.style.display = "";
        t.setAttribute("text-anchor", "start");
        fit(t, label, b.width - 10);
        const next = `translate(${(b.x + 5).toFixed(1)},${(b.y + PAD_T / 2 + fs * CAP + 0.5).toFixed(1)})`;
        t.setAttribute("transform", next);
        t.__fvSet = next;
      } else {
        g.classList.add("fv-leaf");
        t.style.visibility = fs * scaleOf(tr) < MIN_TILE_FONT ? "hidden" : "";
        t.__fvSet = tr;
      }
    });
  }

  function hook() {
    const gd = document.querySelector("#graph-map .js-plotly-plot");
    if (!gd || !gd.on || gd.__fvHooked) return;
    gd.__fvHooked = true;
    let timer = null;
    const soon = (ms) => { clearTimeout(timer); timer = setTimeout(() => polish(gd), ms); };
    gd.on("plotly_afterplot", () => soon(0));
    gd.on("plotly_animated", () => soon(0));
    // zoom transitions tween the labels frame by frame; tidy up once they settle
    new MutationObserver(() => soon(90)).observe(gd, {subtree: true, childList: true,
                                                      attributes: true, attributeFilter: ["transform"]});
    soon(0);
  }
  // the graph mounts the first time the Map tab opens; Plotly reuses the node afterwards
  setInterval(hook, 500);
})();
