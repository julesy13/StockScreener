/* "Fuji morning" backdrop: a cream → peach → mauve → slate → navy gradient with
   soft wavy contour lines. Both layers scroll with the page but slower than the
   cards in front of them (parallax): the gradient at GRAD_SPEED, the contour
   lines a little faster at LINE_SPEED, which gives the scene depth. Each layer
   is sized so its last pixel lines up with the bottom of the page, so every page
   — long or short — runs the full cream-to-navy palette. The markup lives in
   app.index_string (#bg-scene). */
(function () {
  "use strict";
  const GRAD_SPEED = 0.22;          // 1 = moves with the cards, 0 = fixed
  const LINE_SPEED = 0.38;
  const LINE_GAP   = 250;           // average px between contour lines
  const SVG_NS = "http://www.w3.org/2000/svg";

  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
  let scene, grad, lines, svg;
  let vh = 0, kG = GRAD_SPEED, kL = LINE_SPEED, gradH = 0, linesH = 0, drawnW = 0, drawnH = 0;
  let ticking = false;

  // deterministic pseudo-random numbers: the lines keep their shape on every
  // redraw, and a taller page only adds lines below the existing ones
  function rng(seed) {
    return function () {
      seed = (seed + 0x6D2B79F5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // a gentle wave across the full width: two sine components + a slow tilt
  function wave(rand, w, y0) {
    const a1 = 14 + rand() * 30, f1 = (0.7 + rand() * 1.1) * Math.PI * 2 / w, p1 = rand() * 6.28;
    const a2 = 6 + rand() * 14,  f2 = (1.8 + rand() * 2.2) * Math.PI * 2 / w, p2 = rand() * 6.28;
    const tilt = (rand() - 0.5) * 50;
    const pts = [];
    for (let x = -40; x <= w + 40; x += 32) {
      pts.push([x, y0 + a1 * Math.sin(x * f1 + p1) + a2 * Math.sin(x * f2 + p2) + tilt * (x / w - 0.5)]);
    }
    return pts;
  }

  // Catmull-Rom → cubic Bézier for a smooth path through the points
  function smooth(pts) {
    let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2;
      const c1x = p1[0] + (p2[0] - p0[0]) / 6, c1y = p1[1] + (p2[1] - p0[1]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6, c2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += `C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
    }
    return d;
  }

  function el(name, attrs) {
    const n = document.createElementNS(SVG_NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }

  function drawLines(w, h) {
    drawnW = w; drawnH = h;
    const rand = rng(20251202);
    const s = el("svg", {width: w, height: h, viewBox: `0 0 ${w} ${h}`, preserveAspectRatio: "none"});
    const defs = el("defs", {});
    // each band between two contour lines is a touch lighter at its top edge,
    // which reads as the stepped "contour band" look of the reference
    const band = el("linearGradient", {id: "bg-band", x1: 0, y1: 0, x2: 0, y2: 1});
    band.appendChild(el("stop", {offset: "0", "stop-color": "#fff", "stop-opacity": "0.16"}));
    band.appendChild(el("stop", {offset: "0.55", "stop-color": "#fff", "stop-opacity": "0.03"}));
    band.appendChild(el("stop", {offset: "1", "stop-color": "#fff", "stop-opacity": "0"}));
    defs.appendChild(band);
    s.appendChild(defs);

    const waves = [];
    let y = 120 + rand() * 60;
    while (y < h + 80) {
      waves.push(wave(rand, w, y));
      y += LINE_GAP * (0.65 + rand() * 0.7);
    }
    const fills = el("g", {}), strokes = el("g", {fill: "none", stroke: "#fff", "stroke-linecap": "round"});
    waves.forEach((pts, i) => {
      const next = waves[i + 1];
      const bottom = next ? next.slice().reverse() : [[w + 40, h + 80], [-40, h + 80]];
      const area = smooth(pts) + " L" + bottom.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" L") + " Z";
      fills.appendChild(el("path", {d: area, fill: "url(#bg-band)"}));
      // lines are faint on the cream top and brighter over the darker blues below
      const depth = Math.min(1, pts[0][1] / Math.max(h, 1));
      strokes.appendChild(el("path", {
        d: smooth(pts), "stroke-width": (1 + depth * 0.5).toFixed(2),
        "stroke-opacity": (0.5 + depth * 0.3).toFixed(2),
      }));
    });
    s.appendChild(fills);
    s.appendChild(strokes);
    if (svg) svg.remove();
    svg = s;
    lines.appendChild(svg);
  }

  function apply() {
    ticking = false;
    const y = window.scrollY || window.pageYOffset || 0;
    grad.style.transform = `translate3d(0,${(-y * kG).toFixed(1)}px,0)`;
    lines.style.transform = `translate3d(0,${(-y * kL).toFixed(1)}px,0)`;
  }

  function onScroll() {
    if (!ticking) { ticking = true; requestAnimationFrame(apply); }
  }

  function measure() {
    vh = window.innerHeight;
    const w = document.documentElement.clientWidth;
    const maxScroll = Math.max(0, document.documentElement.scrollHeight - vh);
    const still = reduced && reduced.matches;
    kG = still ? 0 : GRAD_SPEED;
    kL = still ? 0 : LINE_SPEED;
    gradH = Math.round(vh + maxScroll * kG);
    linesH = Math.round(vh + maxScroll * kL);
    grad.style.height = gradH + "px";
    lines.style.height = linesH + "px";
    // redraw the lines when the size changes enough to matter (they are cheap, ~20 paths)
    if (w !== drawnW || Math.abs(linesH - drawnH) > 24) drawLines(w, linesH);
    apply();
  }

  let measureTimer = null;
  function scheduleMeasure() {
    clearTimeout(measureTimer);
    measureTimer = setTimeout(measure, 60);
  }

  function init() {
    scene = document.getElementById("bg-scene");
    if (!scene) return;
    grad = scene.querySelector(".bg-grad");
    lines = scene.querySelector(".bg-lines");
    measure();
    window.addEventListener("scroll", onScroll, {passive: true});
    window.addEventListener("resize", scheduleMeasure);
    if (reduced && reduced.addEventListener) reduced.addEventListener("change", measure);
    // page height changes whenever Dash renders content or the tab changes
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(scheduleMeasure);
      const watch = () => {
        const app = document.getElementById("react-entry-point");
        if (app) ro.observe(app); else setTimeout(watch, 200);
      };
      watch();
    } else {
      setInterval(measure, 1000);
    }
    requestAnimationFrame(() => scene.classList.add("is-ready"));
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
