<script>
  import { select } from "./selection.js";
  // The whole board, drawn in board millimetres: safe area, ruler, motors, paper, the drawing
  // (ghost + what's been drawn up to ui.t) and the live pen. Cached in layers so scrubbing and
  // live progress stay cheap even for big drawings.
  import { live, ui, act, toast, currentPaper, drawActions } from "./live.svelte.js";
  import { api } from "./api.js";
  import { safeMask } from "./geom.js";

  let wrap = $state(),
    canvas = $state();
  let W = $state(400),
    H = $state(600);
  let hover = $state(null);
  const dpr = typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1;

  const board = $derived(live.settings?.board ?? { w: 600, h: 1200 });
  const paper = $derived(currentPaper());
  const origin = $derived(paper ? { x: paper.x + ui.offset.x, y: paper.y + ui.offset.y } : { x: 0, y: 0 });
  const mask = $derived(safeMask(live.motors, board));

  const view = $derived.by(() => {
    const p = ui.preview;
    if (ui.view === "paper" && paper) return [paper.x - 15, paper.y - 15, paper.w + 30, paper.h + 30];
    if (ui.view === "drawing" && p && p.bbox[2] > p.bbox[0]) {
      const b = p.bbox;
      return [origin.x + b[0] - 10, origin.y + b[1] - 10, b[2] - b[0] + 20, b[3] - b[1] + 20];
    }
    return [-12, -12, board.w + 24, board.h + 24];
  });
  // zoom and pan on top of the view (pinch, two-finger drag, wheel, the map); a new view starts unzoomed
  let zoom = $state(1);
  let pan = $state({ x: 0, y: 0 }); // mm the centre of the view has moved
  const resetZoom = () => ((zoom = 1), (pan = { x: 0, y: 0 }));
  $effect(() => {
    void ui.view;
    resetZoom();
  });
  const xf = $derived.by(() => {
    const [vx, vy, vw, vh] = view;
    const s = Math.min(W / vw, H / vh) * zoom;
    const cx = vx + vw / 2 + pan.x, cy = vy + vh / 2 + pan.y;
    return { s, ox: W / 2 - cx * s, oy: H / 2 - cy * s };
  });
  // zoom by `by` keeping the board point under screen point (sx, sy) where it is
  function zoomAt(by, sx, sy) {
    const z = Math.min(60, Math.max(0.5, zoom * by));
    const bx = (sx - xf.ox) / xf.s, bym = (sy - xf.oy) / xf.s;
    const s1 = (xf.s / zoom) * z;
    const [vx, vy, vw, vh] = view;
    zoom = z;
    // the new centre: sx = bx * s1 + W/2 - cx * s1, so cx = bx + (W/2 - sx) / s1
    pan = { x: bx + (W / 2 - sx) / s1 - (vx + vw / 2), y: bym + (H / 2 - sy) / s1 - (vy + vh / 2) };
    gestured();
  }
  function panBy(dx, dy) {
    pan = { x: pan.x - dx / xf.s, y: pan.y - dy / xf.s };
    gestured();
  }
  // while zooming or panning, the cached layers are just scaled and moved (fast); a moment after the
  // fingers stop they're drawn again, sharp, at the new scale
  let lastGesture = 0;
  let settle = $state(0);
  let settleTimer;
  function gestured() {
    lastGesture = performance.now();
    clearTimeout(settleTimer);
    settleTimer = setTimeout(() => settle++, 180);
  }
  const X = (x) => x * xf.s + xf.ox;
  const Y = (y) => y * xf.s + xf.oy;

  function layer() {
    const c = new OffscreenCanvas(Math.max(1, Math.round(W * dpr)), Math.max(1, Math.round(H * dpr)));
    const ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return [c, ctx];
  }

  // pens: colour and nib width for each stroke's pen (stroke[3]); a preview without them is one black pen
  const DARK = "#232629";
  const penOf = (p, k) => p?.pens?.[k ?? 0] ?? p?.pens?.[0] ?? { color: DARK, width: 0.6 };
  // the line it leaves: nib plus the ink's bleed, when the hub worked that out
  const penPx = (pen) => Math.max(1, (pen.line || pen.width || 0.6) * xf.s);
  // showing one pen alone: the strokes [a, b) that pen draws, or null for all of them
  const soloRange = $derived.by(() => {
    const r = ui.solo != null && ui.preview?.inks?.find((q) => q[0] === ui.solo);
    return r ? [r[1], r[2]] : null;
  });
  // and the time it's busy, so only its own travel moves show
  const soloTime = (p) => {
    const r = soloRange;
    if (!r) return null;
    if (r[1] <= r[0]) return [Infinity, -Infinity];
    return [p.strokes[r[0]][0], p.strokes[r[1] - 1][1]];
  };
  // draw strokes [from, to) in runs that share a pen: one path per run
  function strokeRuns(ctx, p, from, to, ox, oy, widthOf) {
    if (soloRange) {
      from = Math.max(from, soloRange[0]);
      to = Math.min(to, soloRange[1]);
    }
    let k = from;
    while (k < to) {
      const pen = p.strokes[k][3] ?? 0;
      const st = penOf(p, pen);
      ctx.strokeStyle = st.color;
      ctx.lineWidth = widthOf(st);
      ctx.beginPath();
      while (k < to && (p.strokes[k][3] ?? 0) === pen) polyline(ctx, p.strokes[k++][2], ox, oy);
      ctx.stroke();
    }
  }

  function polyline(ctx, pts, ox, oy) {
    ctx.moveTo(X(pts[0] + ox), Y(pts[1] + oy));
    for (let i = 2; i < pts.length; i += 2) ctx.lineTo(X(pts[i] + ox), Y(pts[i + 1] + oy));
  }

  // ---- base layer: everything that doesn't change with time
  let base = null,
    baseKey = "";
  function buildBase(key) {
    const [c, ctx] = layer();
    ctx.fillStyle = "#e8eaec";
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "#fcfcfc";
    ctx.fillRect(X(0), Y(0), board.w * xf.s, board.h * xf.s);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(mask.canvas, X(0), Y(0), mask.canvas.width * mask.step * xf.s, mask.canvas.height * mask.step * xf.s);
    // ruler every 100 mm (10 mm when zoomed in)
    const step = xf.s > 3 ? 10 : 100;
    ctx.strokeStyle = "rgba(0,0,0,0.07)";
    ctx.fillStyle = "#8a9299";
    ctx.font = "10px system-ui, sans-serif";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0; x <= board.w; x += step) {
      ctx.moveTo(Math.round(X(x)) + 0.5, Y(0));
      ctx.lineTo(Math.round(X(x)) + 0.5, Y(board.h));
    }
    for (let y = 0; y <= board.h; y += step) {
      ctx.moveTo(X(0), Math.round(Y(y)) + 0.5);
      ctx.lineTo(X(board.w), Math.round(Y(y)) + 0.5);
    }
    ctx.stroke();
    const labelEvery = step * (xf.s * step < 40 ? 5 : 1);
    for (let x = 0; x <= board.w; x += labelEvery) ctx.fillText(String(x), X(x) + 2, Math.max(Y(0), 0) + 11);
    for (let y = labelEvery; y <= board.h; y += labelEvery) ctx.fillText(String(y), Math.max(X(0), 0) + 2, Y(y) - 2);
    ctx.strokeStyle = "#b7bcc1";
    ctx.strokeRect(X(0) + 0.5, Y(0) + 0.5, board.w * xf.s, board.h * xf.s);
    for (const [mx, my] of live.motors) {
      ctx.fillStyle = "#31363b";
      ctx.beginPath();
      ctx.arc(X(mx), Y(my), 4, 0, 7);
      ctx.fill();
    }
    if (paper) {
      ctx.shadowColor = "rgba(0,0,0,0.18)";
      ctx.shadowBlur = 6;
      ctx.fillStyle = "#fff";
      ctx.fillRect(X(paper.x), Y(paper.y), paper.w * xf.s, paper.h * xf.s);
      ctx.shadowBlur = 0;
      ctx.strokeStyle = "#9aa1a8";
      ctx.strokeRect(X(paper.x) + 0.5, Y(paper.y) + 0.5, paper.w * xf.s, paper.h * xf.s);
    }
    const p = ui.preview;
    if (p) {
      const b = p.bbox;
      ctx.strokeStyle = ui.draggable ? "#3daee9" : "rgba(61,174,233,0.5)";
      ctx.setLineDash([4, 3]);
      ctx.strokeRect(X(origin.x + b[0]), Y(origin.y + b[1]), (b[2] - b[0]) * xf.s, (b[3] - b[1]) * xf.s);
      ctx.setLineDash([]);
      // the ghost of what's still to draw: each pen's colour, faint and thin
      ctx.globalAlpha = 0.22;
      ctx.lineJoin = "round";
      strokeRuns(ctx, p, 0, p.strokes.length, origin.x, origin.y, () => 1);
      ctx.globalAlpha = 1;
    }
    base = c;
    baseKey = key;
  }

  // ---- ink layer: strokes (and travels) finished by ui.t, drawn incrementally
  let ink = null,
    inkCtx = null,
    inkKey = "",
    inkK = 0,
    travK = 0,
    inkT = -1;
  function updateInk(key, t) {
    const p = ui.preview;
    if (!p) return;
    if (key !== inkKey || t < inkT) {
      [ink, inkCtx] = layer();
      inkKey = key;
      inkK = travK = 0;
    }
    inkT = t;
    const ctx = inkCtx;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    if (ui.showTravel) {
      ctx.strokeStyle = "rgba(235,90,140,0.45)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      const st = soloTime(p);
      while (travK < p.travels.length && p.travels[travK][1] <= t) {
        const [t0, t1, x0, y0, x1, y1] = p.travels[travK++];
        if (st && (t1 < st[0] - 1 || t0 > st[1])) continue; // another pen's travel
        ctx.moveTo(X(x0 + origin.x), Y(y0 + origin.y));
        ctx.lineTo(X(x1 + origin.x), Y(y1 + origin.y));
      }
      ctx.stroke();
    }
    // ink: each pen at its real width; multiply, so overlapping colours darken like real ink
    let k = inkK;
    while (k < p.strokes.length && p.strokes[k][1] <= t) k++;
    ctx.globalCompositeOperation = "multiply";
    strokeRuns(ctx, p, inkK, k, origin.x, origin.y, penPx);
    // where the pen lands it leaves a blot (pens with a "blot on landing" in their preset)
    for (let j = inkK; j < k; j++) {
      if (soloRange && (j < soloRange[0] || j >= soloRange[1])) continue;
      const pen = penOf(p, p.strokes[j][3]);
      if (!pen.dot) continue;
      const q = p.strokes[j][2];
      ctx.fillStyle = pen.color;
      ctx.beginPath();
      ctx.arc(X(q[0] + origin.x), Y(q[1] + origin.y), Math.max(1, (((pen.line || pen.width || 0.5) + pen.dot) / 2) * xf.s), 0, 7);
      ctx.fill();
    }
    ctx.globalCompositeOperation = "source-over";
    inkK = k;
  }

  // where the pen is at time t in the preview (for the scrub marker), and the partial stroke
  function partial(t) {
    const p = ui.preview;
    const s = p.strokes[inkK];
    if (s && s[0] < t) {
      const n = s[2].length / 2;
      const f = Math.min(1, (t - s[0]) / Math.max(1e-6, s[1] - s[0])) * (n - 1);
      const k = Math.floor(f);
      const pts = s[2].slice(0, (k + 1) * 2);
      if (k + 1 < n) {
        const a = f - k;
        pts.push(s[2][k * 2] + (s[2][k * 2 + 2] - s[2][k * 2]) * a, s[2][k * 2 + 1] + (s[2][k * 2 + 3] - s[2][k * 2 + 1]) * a);
      }
      return { pts, at: [pts[pts.length - 2], pts[pts.length - 1]], down: true };
    }
    const tr = p.travels[travK];
    if (tr && tr[0] < t) {
      const a = Math.min(1, (t - tr[0]) / Math.max(1e-6, tr[1] - tr[0]));
      return { pts: null, at: [tr[2] + (tr[4] - tr[2]) * a, tr[3] + (tr[5] - tr[3]) * a], down: false };
    }
    return null;
  }

  // the selected shape (and one being drawn or moved, before the hub has redrawn it): its outline,
  // and a dashed box around it
  function drawOverlay(ctx) {
    const d = ui.draw;
    ctx.save();
    ctx.strokeStyle = "#3daee9";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    let bounds;
    for (const i of d.selected) {
      for (const pts of outline(d.shapes[i])) polyline(ctx, pts, origin.x, origin.y);
      const b = shapeBounds(i);
      if (b) bounds = bounds ? [Math.min(bounds[0], b[0]), Math.min(bounds[1], b[1]),
        Math.max(bounds[2], b[2]), Math.max(bounds[3], b[3])] : b;
    }
    ctx.stroke();
    ctx.setLineDash([4, 3]);
    for (const b of [bounds, marquee]) {
      if (b) ctx.strokeRect(X(origin.x + b[0]), Y(origin.y + b[1]), (b[2]-b[0])*xf.s, (b[3]-b[1])*xf.s);
    }
    ctx.restore();
  }

  let layersXf = null; // the transform the cached layers were drawn at
  function render() {
    if (!canvas) return;
    const key = [W, H, xf.s.toFixed(5), xf.ox.toFixed(2), xf.oy.toFixed(2), JSON.stringify(paper), JSON.stringify(board),
      JSON.stringify(live.motors), ui.previewKey, JSON.stringify(ui.preview?.pens ?? null), ui.offset.x, ui.offset.y,
      ui.showTravel, ui.draggable, soloRange?.join() ?? ""].join("|");
    const ctx = canvas.getContext("2d");
    const p = ui.preview;
    // mid-gesture: scale and move the layers as they are (redrawing a big drawing each frame is slow)
    const quick = base && layersXf && performance.now() - lastGesture < 160 && key !== baseKey;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    if (quick) {
      const a = xf.s / layersXf.s;
      ctx.fillStyle = "#e8eaec";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.setTransform(a, 0, 0, a, (xf.ox - layersXf.ox * a) * dpr, (xf.oy - layersXf.oy * a) * dpr);
      ctx.drawImage(base, 0, 0);
      if (p && ink) ctx.drawImage(ink, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    } else {
      if (key !== baseKey) {
        buildBase(key);
        layersXf = { ...xf };
      }
      ctx.drawImage(base, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    if (p && !quick) {
      updateInk(key, ui.t);
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(ink, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    if (p) {
      if (ui.t < p.total - 1e-6) {
        const part = partial(ui.t);
        if (part?.pts && (!soloRange || (inkK >= soloRange[0] && inkK < soloRange[1]))) {
          const pen = penOf(p, p.strokes[inkK]?.[3]);
          ctx.strokeStyle = pen.color;
          ctx.lineWidth = penPx(pen);
          ctx.lineJoin = ctx.lineCap = "round";
          ctx.beginPath();
          polyline(ctx, part.pts, origin.x, origin.y);
          ctx.stroke();
        }
        if (part) {
          const cx = X(part.at[0] + origin.x),
            cy = Y(part.at[1] + origin.y);
          ctx.strokeStyle = ctx.fillStyle = "#da4453";
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(cx, cy, 5, 0, 7);
          part.down ? ctx.fill() : ctx.stroke();
        }
      }
    }
    const cr = live.plotter?.cradle;
    if (cr) {                                   // the cradle: a little cup
      const cx = X(cr[0]),
        cy = Y(cr[1]);
      ctx.strokeStyle = "#9aa1a8";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(cx - 11, cy - 6);
      ctx.lineTo(cx - 7, cy + 9);
      ctx.lineTo(cx + 7, cy + 9);
      ctx.lineTo(cx + 11, cy - 6);
      ctx.stroke();
    }
    const tg = live.settings?.target;
    if (tg) {                                   // the recovery target: a small ringed cross
      const cx = X(tg.x),
        cy = Y(tg.y);
      ctx.strokeStyle = "#9aa1a8";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, 7, 0, 7);
      ctx.moveTo(cx - 11, cy);
      ctx.lineTo(cx + 11, cy);
      ctx.moveTo(cx, cy - 11);
      ctx.lineTo(cx, cy + 11);
      ctx.stroke();
    }
    if (ui.draw) drawOverlay(ctx);
    // a pen's area: the one being drawn, or the current pen's
    const ar = ui.areaPick?.cur ?? ui.areaShow;
    if (ar && p) {
      ctx.save();
      ctx.strokeStyle = "#f67400";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(X(ar.x + origin.x), Y(ar.y + origin.y), ar.w * xf.s, ar.h * xf.s);
      ctx.restore();
    }
    const pen = live.plotter?.pen;
    if (pen) {
      const cx = X(pen[0]),
        cy = Y(pen[1]);
      ctx.strokeStyle = ctx.fillStyle = live.connected ? "#27ae60" : "#9aa1a8";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(cx, cy, 8, 0, 7);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(cx, cy, live.plotter.pen_down ? 4 : 2, 0, 7);
      ctx.fill();
    }
  }

  $effect(() => {
    // touch everything render() depends on, then draw once per animation frame
    void [W, H, view, xf, marquee, settle, paper, board, live.motors, ui.previewKey, ui.offset.x, ui.offset.y, ui.t, ui.showTravel,
      ui.draggable, live.plotter?.pen?.[0], live.plotter?.pen?.[1], live.plotter?.pen_down, live.connected, live.spool.phase,
      ui.draw ? JSON.stringify(ui.draw) : "", JSON.stringify(ui.areaPick ?? null), JSON.stringify(ui.areaShow ?? null),
      live.plotter?.cradle?.[0], live.plotter?.cradle?.[1], live.settings?.target?.x, live.settings?.target?.y, soloRange];
    const id = requestAnimationFrame(render);
    return () => cancelAnimationFrame(id);
  });

  $effect(() => {
    const ro = new ResizeObserver(([e]) => {
      W = Math.max(50, Math.floor(e.contentRect.width));
      H = Math.max(50, Math.floor(e.contentRect.height));
    });
    ro.observe(wrap);
    return () => ro.disconnect();
  });

  // the drawing toolbar: [tool, label, key, svg path(s) in a 20 × 20 box]
  const TOOLS = [
    ["select", "Select and move", "V", "M5 3l10 6.5-4.6 1.2 2.6 5-2 1-2.6-5L5 15z"],
    ["line", "Line (Shift: straight or 45°)", "L", "M4 16L16 4"],
    ["rect", "Rectangle (Shift: square)", "R", "M3.5 5.5h13v9h-13z"],
    ["ellipse", "Ellipse (Shift: circle)", "E", "M10 4.5c4 0 7 2.5 7 5.5s-3 5.5-7 5.5-7-2.5-7-5.5 3-5.5 7-5.5z"],
    ["path", "Freehand", "F", "M3 13c1.5-5 3.5-6.5 5-3s2.5 5 4.5 1 3.5-5 4.5-4"],
    ["text", "Text (click where it starts)", "T", "M4.5 4.5h11M10 4.5V16M7.5 16h5"],
  ];

  // ---- drawing on a blank page (ui.draw, set by Draw.svelte): shapes in paper mm, made and moved here
  const snapMM = (v) => Math.round(v * 2) / 2;
  let dd = null; // what the pointer is doing to the drawing: {kind: "create"|"move", ...}
  function outline(sh, n = 48) {
    // the shape's lines in paper mm (text: none; it's picked by its box)
    if (sh.type === "line") return [[sh.x1, sh.y1, sh.x2, sh.y2]];
    if (sh.type === "rect") return [[sh.x, sh.y, sh.x + sh.w, sh.y, sh.x + sh.w, sh.y + sh.h, sh.x, sh.y + sh.h, sh.x, sh.y]];
    if (sh.type === "ellipse") {
      const pts = [];
      for (let k = 0; k <= n; k++) pts.push(sh.cx + sh.rx * Math.cos((k / n) * 2 * Math.PI), sh.cy + sh.ry * Math.sin((k / n) * 2 * Math.PI));
      return [pts];
    }
    if (sh.type === "path") return [sh.points.flat()];
    return [];
  }
  function segDist(px, py, ax, ay, bx, by) {
    const vx = bx - ax, vy = by - ay;
    const t = Math.max(0, Math.min(1, ((px - ax) * vx + (py - ay) * vy) / Math.max(1e-9, vx * vx + vy * vy)));
    return Math.hypot(px - ax - t * vx, py - ay - t * vy);
  }
  // the box the hub measured for shape i, moved along if the shape has moved since
  function boxOf(i) {
    const d = ui.draw, b = d.boxes?.[i], was = d.sent?.[i], sh = d.shapes[i];
    if (!b || !was || !sh) return null;
    const dx = (sh.x ?? sh.x1 ?? sh.cx ?? 0) - (was.x ?? was.x1 ?? was.cx ?? 0);
    const dy = (sh.y ?? sh.y1 ?? sh.cy ?? 0) - (was.y ?? was.y1 ?? was.cy ?? 0);
    return [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy];
  }
  let marquee = $state(null);
  function shapeBounds(i) {
    const sh = ui.draw.shapes[i];
    if (sh.type === "text") return boxOf(i);
    let b = null;
    for (const pts of outline(sh)) for (let k = 0; k < pts.length; k += 2) {
      const x = pts[k], y = pts[k+1];
      if (!b) b = [x,y,x,y];
      else {
        b[0] = Math.min(b[0],x); b[1] = Math.min(b[1],y);
        b[2] = Math.max(b[2],x); b[3] = Math.max(b[3],y);
      }
    }
    return b;
  }
  function hitShape(x, y) {
    const d = ui.draw, tol = Math.max(1.5, 10 / xf.s);
    for (let i = d.shapes.length - 1; i >= 0; i--) {
      const sh = d.shapes[i];
      if (sh.type === "text") {
        const b = boxOf(i);
        if (b && x >= b[0] - tol && x <= b[2] + tol && y >= b[1] - tol && y <= b[3] + tol) return i;
        continue;
      }
      for (const pts of outline(sh))
        for (let k = 2; k < pts.length; k += 2) if (segDist(x, y, pts[k - 2], pts[k - 1], pts[k], pts[k + 1]) <= tol) return i;
      if (sh.type === "path" && sh.points.length === 1 && Math.hypot(x - sh.points[0][0], y - sh.points[0][1]) <= tol) return i;
    }
    return null;
  }
  function moved(sh, dx, dy) {
    const c = JSON.parse(JSON.stringify(sh));
    if (c.type === "line") Object.assign(c, { x1: c.x1 + dx, y1: c.y1 + dy, x2: c.x2 + dx, y2: c.y2 + dy });
    else if (c.type === "ellipse") Object.assign(c, { cx: c.cx + dx, cy: c.cy + dy });
    else if (c.type === "path") c.points = c.points.map(([px, py]) => [px + dx, py + dy]);
    else Object.assign(c, { x: c.x + dx, y: c.y + dy });
    return c;
  }
  function drawDown(e, pt) {
    const d = ui.draw;
    const x = snapMM(pt[0] - origin.x), y = snapMM(pt[1] - origin.y);
    if (d.tool === "select") {
      const i = hitShape(pt[0] - origin.x, pt[1] - origin.y);
      if (i != null) {
        if (!d.selected.includes(i)) select(d, e.shiftKey ? [...d.selected, i] : [i]);
        dd = { kind: "move", x, y, originals: d.selected.map(i => [i, $state.snapshot(d.shapes[i])]) };
        d.dragging = true;
      } else {
        const keep = e.shiftKey ? [...d.selected] : [];
        select(d, keep);
        dd = { kind: "box", x, y, keep };
      }
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    let sh;
    if (d.tool === "line") sh = { type: "line", x1: x, y1: y, x2: x, y2: y };
    else if (d.tool === "rect") sh = { type: "rect", x, y, w: 0, h: 0 };
    else if (d.tool === "ellipse") sh = { type: "ellipse", cx: x, cy: y, rx: 0, ry: 0 };
    else if (d.tool === "path") sh = { type: "path", points: [[pt[0] - origin.x, pt[1] - origin.y]] };
    else if (d.tool === "text") {
      e.preventDefault(); // keep the focus for the text box the panel opens
      d.shapes.push({ type: "text", x, y, text: "Text", size: d.textSize ?? 6, font: d.font ?? "sans", align: "left" });
      select(d, [d.shapes.length - 1]);
      d.tool = "select";
      d.editText = (d.editText ?? 0) + 1; // the panel puts the cursor in its text box
      return;
    } else return;
    d.shapes.push(sh);
    select(d, [d.shapes.length - 1]);
    dd = { kind: "create", ax: x, ay: y };
    d.dragging = true;
    canvas.setPointerCapture(e.pointerId);
  }
  function drawMove(e, pt) {
    const d = ui.draw;
    if (!dd) return;
    const rx = pt[0] - origin.x, ry = pt[1] - origin.y;
    let x = snapMM(rx), y = snapMM(ry);
    if (dd.kind === "box") {
      marquee = [Math.min(dd.x,x), Math.min(dd.y,y), Math.max(dd.x,x), Math.max(dd.y,y)];
      const hits = d.shapes.flatMap((_, i) => {
        const b = shapeBounds(i);
        return b && b[0]>=marquee[0] && b[1]>=marquee[1] && b[2]<=marquee[2] && b[3]<=marquee[3] ? [i] : [];
      });
      select(d, [...dd.keep, ...hits]);
      return;
    }
    if (dd.kind === "move") {
      for (const [i, original] of dd.originals) d.shapes[i] = moved(original, x - dd.x, y - dd.y);
      return;
    }
    const sh = d.shapes[d.sel];
    const { ax, ay } = dd;
    if (sh.type === "line") {
      if (e.shiftKey) {
        // straight across, straight down, or at 45°
        const a = Math.round(Math.atan2(y - ay, x - ax) / (Math.PI / 4)) * (Math.PI / 4), r = Math.hypot(x - ax, y - ay);
        x = snapMM(ax + r * Math.cos(a));
        y = snapMM(ay + r * Math.sin(a));
      }
      Object.assign(sh, { x2: x, y2: y });
    } else if (sh.type === "rect" || sh.type === "ellipse") {
      let w = x - ax, h = y - ay;
      if (e.shiftKey) {
        const m = Math.max(Math.abs(w), Math.abs(h));
        w = Math.sign(w || 1) * m;
        h = Math.sign(h || 1) * m;
      }
      if (sh.type === "rect") Object.assign(sh, { x: Math.min(ax, ax + w), y: Math.min(ay, ay + h), w: Math.abs(w), h: Math.abs(h) });
      else Object.assign(sh, { cx: ax + w / 2, cy: ay + h / 2, rx: Math.abs(w) / 2, ry: Math.abs(h) / 2 });
    } else if (sh.type === "path") {
      const last = sh.points[sh.points.length - 1];
      if (Math.hypot(rx - last[0], ry - last[1]) >= 0.4) sh.points.push([Math.round(rx * 100) / 100, Math.round(ry * 100) / 100]);
    }
  }
  function drawUp() {
    const d = ui.draw;
    if (dd?.kind === "create" && d.sel != null) {
      const sh = d.shapes[d.sel];
      const size = sh.type === "line" ? Math.hypot(sh.x2 - sh.x1, sh.y2 - sh.y1) : sh.type === "rect" ? Math.max(sh.w, sh.h)
        : sh.type === "ellipse" ? Math.max(sh.rx, sh.ry) : sh.points.length > 1 ? 1 : 0;
      if (size < 0.5) {
        d.shapes.splice(d.sel, 1); // a click, not a drag: nothing drawn
        select(d, []);
      }
    }
    marquee = null;
    dd = null;
    d.dragging = false;
  }

  // ---- pointer: hover readout, drag the drawing, and a menu (right-click, or long-press on touch)
  const toBoard = (e) => {
    const r = canvas.getBoundingClientRect();
    return [(e.clientX - r.left - xf.ox) / xf.s, (e.clientY - r.top - xf.oy) / xf.s];
  };
  let drag = null;
  let areaDrag = null; // a box being drawn for a pen to keep to (drawing mm)
  let menu = $state(null); // {px, py: where on screen; x, y: board mm}
  let press = null; // long-press timer
  function inDrawing([x, y]) {
    const b = ui.preview?.bbox;
    return b && x >= origin.x + b[0] && x <= origin.x + b[2] && y >= origin.y + b[1] && y <= origin.y + b[3];
  }
  function openMenu(e) {
    const [x, y] = toBoard(e);
    const r = wrap.getBoundingClientRect();
    menu = { px: Math.min(e.clientX - r.left, r.width - 230), py: Math.min(e.clientY - r.top, r.height - 130),
             x: Math.round(x * 2) / 2, y: Math.round(y * 2) / 2 };
  }
  // ---- the map (while zoomed in): the whole view, with the part on screen marked; tap or drag to go there
  const seen = $derived([-xf.ox / xf.s, -xf.oy / xf.s, W / xf.s, H / xf.s]);
  const mapInk = $derived.by(() => {
    const p = ui.preview;
    if (!p || zoom <= 1.05) return "";
    const total = p.strokes.reduce((n, s) => n + s[2].length / 2, 0);
    const step = Math.max(1, Math.ceil(total / 6000)); // a sketch is enough
    let d = "";
    for (const s of p.strokes) {
      const q = s[2];
      d += `M${(q[0] + origin.x).toFixed(1)} ${(q[1] + origin.y).toFixed(1)}`;
      for (let i = 2 * step; i < q.length; i += 2 * step) d += `L${(q[i] + origin.x).toFixed(1)} ${(q[i + 1] + origin.y).toFixed(1)}`;
    }
    return d;
  });
  let mapDrag = false;
  function mapGo(e) {
    const svg = e.currentTarget, r = svg.getBoundingClientRect();
    const [vx, vy, vw, vh] = view;
    const bx = vx + ((e.clientX - r.left) / r.width) * vw, by = vy + ((e.clientY - r.top) / r.height) * vh;
    pan = { x: bx - (vx + vw / 2), y: by - (vy + vh / 2) };
    gestured();
  }
  function mapDown(e) {
    mapDrag = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    mapGo(e);
  }
  const mapMove = (e) => mapDrag && mapGo(e);

  // ---- two fingers: pinch to zoom, drag to pan (whatever one finger had started is called off)
  const touches = new Map(); // pointerId -> [clientX, clientY]
  let pinch = null; // {d, mx, my}: last distance and midpoint
  let panDrag = null; // middle mouse button: [clientX, clientY]
  const local = (cx, cy) => {
    const r = canvas.getBoundingClientRect();
    return [cx - r.left, cy - r.top];
  };
  function pinchState() {
    const [a, b] = [...touches.values()];
    return { d: Math.hypot(a[0] - b[0], a[1] - b[1]), mx: (a[0] + b[0]) / 2, my: (a[1] + b[1]) / 2 };
  }
  function callOffOneFinger() {
    if (press) clearTimeout(press.t);
    press = null;
    drag = null;
    if (ui.draw && dd) {
      if (dd.kind === "create" && ui.draw.sel != null) {
        ui.draw.shapes.splice(ui.draw.sel, 1); // the first finger had started a shape: not meant
        select(ui.draw, []);
      } else if (dd.kind === "move" && ui.draw.sel != null) {
        for (const [i, original] of dd.originals) ui.draw.shapes[i] = original; // or moved one: put it back
      }
      marquee = null;
      dd = null;
      ui.draw.dragging = false;
    }
  }
  function onWheel(e) {
    e.preventDefault();
    const [sx, sy] = local(e.clientX, e.clientY);
    const k = e.deltaMode === 1 ? 16 : 1; // lines -> px
    if (!e.ctrlKey && Math.abs(e.deltaX) > 0) panBy(-e.deltaX * k, -e.deltaY * k); // trackpad: two-finger scroll
    else zoomAt(Math.exp(-e.deltaY * k * (e.ctrlKey ? 0.01 : 0.0015)), sx, sy); // wheel, or trackpad pinch
  }
  $effect(() => {
    if (!canvas) return;
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  });

  function down(e) {
    if (e.button === 2) return; // the context menu deals with it
    menu = null;
    if (e.pointerType === "touch") {
      touches.set(e.pointerId, [e.clientX, e.clientY]);
      if (touches.size === 2) {
        callOffOneFinger();
        pinch = pinchState();
        return;
      }
      if (touches.size > 2) return;
    }
    if (e.button === 1) {
      e.preventDefault();
      panDrag = [e.clientX, e.clientY];
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    const pt = toBoard(e);
    if (ui.areaPick?.active && e.button === 0) {
      areaDrag = { x: pt[0] - origin.x, y: pt[1] - origin.y };
      ui.areaPick = { for: ui.areaPick.for, active: true, cur: { x: areaDrag.x, y: areaDrag.y, w: 0, h: 0 } };
      canvas.setPointerCapture(e.pointerId);
      return;
    }
    if (ui.draw && e.button === 0) return drawDown(e, pt);
    if (e.pointerType !== "mouse") {
      const at = { x: e.clientX, y: e.clientY, clientX: e.clientX, clientY: e.clientY };
      press = { at, t: setTimeout(() => ((press = null), (drag = null), openMenu(at)), 550) };
    }
    if (ui.draggable && inDrawing(pt)) {
      drag = { pt, off: { ...ui.offset } };
      canvas.setPointerCapture(e.pointerId);
    }
  }
  function move(e) {
    if (touches.has(e.pointerId)) touches.set(e.pointerId, [e.clientX, e.clientY]);
    if (pinch && touches.size >= 2) {
      const now = pinchState();
      const [sx, sy] = local(now.mx, now.my);
      if (pinch.d > 0) zoomAt(now.d / pinch.d, sx, sy);
      panBy(now.mx - pinch.mx, now.my - pinch.my);
      pinch = now;
      return;
    }
    if (panDrag) {
      panBy(e.clientX - panDrag[0], e.clientY - panDrag[1]);
      panDrag = [e.clientX, e.clientY];
      return;
    }
    if (touches.size > 1) return;
    const [x, y] = toBoard(e);
    hover = [x, y];
    if (areaDrag) {
      const ax = x - origin.x, ay = y - origin.y;
      ui.areaPick = { for: ui.areaPick?.for, active: true, cur: { x: Math.min(ax, areaDrag.x), y: Math.min(ay, areaDrag.y), w: Math.abs(ax - areaDrag.x), h: Math.abs(ay - areaDrag.y) } };
      return;
    }
    if (ui.draw) return drawMove(e, [x, y]);
    if (press && Math.hypot(e.clientX - press.at.x, e.clientY - press.at.y) > 8) {
      clearTimeout(press.t);
      press = null;
    }
    if (drag) {
      ui.offset = { x: Math.round((drag.off.x + x - drag.pt[0]) * 2) / 2, y: Math.round((drag.off.y + y - drag.pt[1]) * 2) / 2 };
    }
  }
  function up(e) {
    touches.delete(e?.pointerId);
    if (pinch) {
      if (touches.size < 2) pinch = null; // lifting one finger doesn't start anything
      return;
    }
    if (panDrag) {
      panDrag = null;
      return;
    }
    if (areaDrag) {
      const r = ui.areaPick?.cur;
      areaDrag = null;
      const round = (v) => Math.round(v * 2) / 2;
      ui.areaPick = r && r.w > 2 && r.h > 2 ? { for: ui.areaPick?.for, rect: { x: round(r.x), y: round(r.y), w: round(r.w), h: round(r.h) } } : null;
      return;
    }
    if (ui.draw) drawUp();
    drag = null;
    if (press) clearTimeout(press.t);
    press = null;
  }
  const free = $derived(live.connected && live.spool.phase === "idle" && live.plotter?.state !== "no_power");
  async function setHere() {
    const m = menu;
    menu = null;
    await act(() => api.post("/api/plotter/set-pen", { x: m.x, y: m.y }), `Pen position set to ${m.x}, ${m.y}`);
  }
  async function moveHere() {
    const m = menu;
    menu = null;
    await act(() => api.post("/api/plotter/goto", { x: m.x, y: m.y, frame: "board" }), `Moving to ${m.x}, ${m.y}`);
  }
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && (menu = null)} />

<div class="board" bind:this={wrap}>
  <canvas
    bind:this={canvas}
    width={Math.round(W * dpr)}
    height={Math.round(H * dpr)}
    style="width:{W}px;height:{H}px;cursor:{ui.draw ? (ui.draw.tool === 'select' ? 'default' : ui.draw.tool === 'text' ? 'text' : 'crosshair') : ui.draggable ? 'move' : 'crosshair'}"
    onpointerdown={down}
    onpointermove={move}
    onpointerup={up}
    onpointercancel={up}
    onpointerleave={() => (hover = null)}
    oncontextmenu={(e) => (e.preventDefault(), openMenu(e))}
  ></canvas>
  <div class="readout">
    {#if hover}board {hover[0].toFixed(0)}, {hover[1].toFixed(0)}
      {#if paper}· paper {(hover[0] - paper.x).toFixed(0)}, {(hover[1] - paper.y).toFixed(0)}{/if}{/if}
  </div>
  {#if ui.draw}
    {@const d = ui.draw}
    <div class="drawbar" role="toolbar" aria-label="drawing tools">
      {#each TOOLS as [k, label, key, path]}
        <button class:on={d.tool === k} title="{label} ({key})" aria-label={label} aria-pressed={d.tool === k} onclick={() => (d.tool = k)}>
          <svg viewBox="0 0 20 20" aria-hidden="true"><path d={path} /></svg>
        </button>
      {/each}
      <span class="sep"></span>
      <button title="Undo (Ctrl+Z)" aria-label="Undo" disabled={!d.canUndo} onclick={() => drawActions.undo?.()}>
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M7.5 4.5L4 8l3.5 3.5M4 8h7.5a4.5 4.5 0 010 9H8" /></svg>
      </button>
      <button title="Redo (Ctrl+Shift+Z)" aria-label="Redo" disabled={!d.canRedo} onclick={() => drawActions.redo?.()}>
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M12.5 4.5L16 8l-3.5 3.5M16 8H8.5a4.5 4.5 0 000 9H12" /></svg>
      </button>
      <span class="sep"></span>
      <button title="Duplicate (Ctrl+D)" aria-label="Duplicate" disabled={d.sel == null} onclick={() => drawActions.duplicate?.()}>
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M7.5 7.5h9v9h-9zM12.5 7.5v-4h-9v9h4" /></svg>
      </button>
      <button class="del" title="Delete (Delete)" aria-label="Delete" disabled={d.sel == null} onclick={() => drawActions.remove?.()}>
        <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M4 6h12M8 6V4h4v2M5.5 6l1 10.5h7l1-10.5M8.5 9v5M11.5 9v5" /></svg>
      </button>
    </div>
  {/if}
  <div class="map" class:big={zoom > 1.05}>
    {#if zoom > 1.05}
      {@const [vx, vy, vw, vh] = view}
      <svg viewBox="{vx} {vy} {vw} {vh}" style="aspect-ratio: {vw} / {vh}" role="img" aria-label="map: the part of the board shown"
        onpointerdown={mapDown} onpointermove={mapMove} onpointerup={() => (mapDrag = false)} onpointercancel={() => (mapDrag = false)}>
        <rect x={-1e4} y={-1e4} width={2e4} height={2e4} fill="#e8eaec" />
        <rect x="0" y="0" width={board.w} height={board.h} fill="#fcfcfc" />
        {#if paper}<rect x={paper.x} y={paper.y} width={paper.w} height={paper.h} fill="white" stroke="#9aa1a8" stroke-width={vw / 200} />{/if}
        {#if mapInk}<path d={mapInk} fill="none" stroke="#232629" stroke-width={vw / 300} stroke-linejoin="round" />{/if}
        {#if live.plotter?.pen}<circle cx={live.plotter.pen[0]} cy={live.plotter.pen[1]} r={vw / 60} fill="#27ae60" />{/if}
        <rect x={seen[0]} y={seen[1]} width={seen[2]} height={seen[3]} fill="rgba(61,174,233,0.15)" stroke="#3daee9" stroke-width={vw / 120} />
      </svg>
    {/if}
    <div class="zoombtns">
      <button title="zoom in" aria-label="zoom in" onclick={() => zoomAt(1.6, W / 2, H / 2)}>+</button>
      <button title="zoom out" aria-label="zoom out" onclick={() => zoomAt(1 / 1.6, W / 2, H / 2)}>−</button>
      {#if zoom > 1.05 || Math.abs(pan.x) + Math.abs(pan.y) > 0.5}<button title="show it all" aria-label="show it all" onclick={resetZoom}>⤢</button>{/if}
    </div>
  </div>
  <div class="viewsel">
    {#each [["board", "Board"], ["paper", "Paper"], ["drawing", "Drawing"]] as [k, label]}
      <button class:on={ui.view === k} onclick={() => (ui.view === k ? resetZoom() : (ui.view = k))}>{label}</button>
    {/each}
  </div>
  {#if live.spool.phase === "idle"}
    <div class="hint">{#if ui.draw}{ui.draw.tool === "select" ? "drag empty space to select shapes · Shift adds to selection · drag a shape to move" : ui.draw.tool === "text" ? "click where the text starts" : "drag to draw · Shift: 45°, square, circle"} · {/if}right-click or long-press: set the pen position / move here{ui.draggable ? " · drag the drawing to place it" : ""}</div>
  {/if}
  {#if menu}
    <div class="menu" style="left:{menu.px}px;top:{menu.py}px" role="menu">
      <div class="where">
        board {menu.x}, {menu.y}{#if paper}{" · "}paper {(menu.x - paper.x).toFixed(1)}, {(menu.y - paper.y).toFixed(1)}{/if}
      </div>
      <button role="menuitem" disabled={!free} onclick={setHere}>
        <strong>The pen is here</strong><span>tell the plotter where the pen is</span>
      </button>
      <button role="menuitem" disabled={!free || !live.plotter?.pen} onclick={moveHere}>
        <strong>Move here</strong><span>lift the pen and go to this point</span>
      </button>
      {#if !free}<div class="note">{live.spool.phase !== "idle" ? "Not while a job is printing." : "The plotter isn't ready."}</div>{/if}
    </div>
    <button class="scrim" aria-label="close menu" onclick={() => (menu = null)} oncontextmenu={(e) => (e.preventDefault(), (menu = null))}></button>
  {/if}
</div>

<style>
  .board {
    position: relative;
    width: 100%;
    height: 100%;
    min-height: 320px;
    overflow: hidden;
    border-radius: 6px;
  }
  canvas {
    display: block;
    touch-action: none;
  }
  .map {
    position: absolute;
    left: 8px;
    bottom: 8px;
    display: flex;
    align-items: flex-end;
    gap: 6px;
  }
  .map svg {
    display: block;
    width: 120px;
    max-height: 170px;
    background: white;
    border-radius: 6px;
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.25);
    touch-action: none;
    cursor: pointer;
  }
  .zoombtns {
    display: flex;
    flex-direction: column;
    gap: 2px;
    background: rgba(255, 255, 255, 0.94);
    border-radius: 8px;
    padding: 3px;
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.18);
  }
  .zoombtns button {
    border: 0;
    background: none;
    width: 32px;
    height: 32px;
    padding: 0;
    font-size: 18px;
    line-height: 1;
    border-radius: 6px;
  }
  .zoombtns button:hover {
    background: var(--accent-soft);
  }
  .readout,
  .hint {
    position: absolute;
    right: 8px;
    font-size: 11px;
    color: var(--muted);
    background: rgba(255, 255, 255, 0.85);
    padding: 1px 6px;
    border-radius: 4px;
    pointer-events: none;
  }
  .readout {
    bottom: 8px;
  }
  .readout:empty {
    display: none;
  }
  .hint {
    bottom: 30px;
  }
  @media (max-width: 800px) {
    .hint {
      display: none; /* phones: the map and zoom buttons need the room, and long-press is the obvious move */
    }
  }
  .scrim {
    position: absolute;
    inset: 0;
    background: none;
    border: 0;
    padding: 0;
    z-index: 4;
    cursor: default;
  }
  .menu {
    position: absolute;
    z-index: 5;
    min-width: 220px;
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 8px;
    box-shadow: 0 6px 22px rgba(0, 0, 0, 0.2);
    padding: 4px;
    display: flex;
    flex-direction: column;
  }
  .menu .where {
    font-size: 11px;
    color: var(--muted);
    padding: 4px 8px 6px;
    border-bottom: 1px solid var(--line);
    margin-bottom: 3px;
    font-variant-numeric: tabular-nums;
  }
  .menu button {
    border: 0;
    background: none;
    text-align: left;
    padding: 7px 8px;
    border-radius: 5px;
    display: flex;
    flex-direction: column;
  }
  .menu button:hover:not(:disabled) {
    background: var(--accent-soft);
  }
  .menu button span {
    font-size: 11px;
    color: var(--muted);
  }
  .menu .note {
    font-size: 11px;
    color: var(--warn);
    padding: 4px 8px;
  }
  .viewsel {
    position: absolute;
    top: 8px;
    right: 8px;
    display: flex;
    gap: 2px;
    background: rgba(255, 255, 255, 0.9);
    border-radius: 6px;
    padding: 2px;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.15);
  }
  .viewsel button {
    border: 0;
    background: none;
    padding: 3px 9px;
    font-size: 12px;
  }
  .viewsel button.on {
    background: var(--accent);
    color: white;
  }
  .drawbar {
    position: absolute;
    top: 8px;
    left: 8px;
    display: flex;
    align-items: center;
    gap: 2px;
    background: rgba(255, 255, 255, 0.94);
    border-radius: 8px;
    padding: 3px;
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.18);
  }
  .drawbar button {
    border: 0;
    background: none;
    width: 32px;
    height: 32px;
    padding: 6px;
    border-radius: 6px;
    color: var(--text);
    display: grid;
    place-items: center;
  }
  .drawbar button:hover:not(:disabled) {
    background: var(--accent-soft);
  }
  .drawbar button.on {
    background: var(--accent);
    color: white;
  }
  .drawbar button.del:hover:not(:disabled) {
    color: var(--bad);
  }
  .drawbar svg {
    width: 20px;
    height: 20px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.6;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .drawbar .sep {
    width: 1px;
    height: 20px;
    background: var(--line);
    margin: 0 3px;
  }
</style>
