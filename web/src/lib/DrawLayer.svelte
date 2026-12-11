<script>
  import { select, nextGroup } from "./selection.js";
  // Shapes drawn on the board (lines, rectangles, ellipses, freehand, lettering): used for a blank-page
  // drawing (Draw.svelte) and for drawing on top of a picture (NewJob.svelte). While this is shown,
  // ui.draw is set and the board has the drawing toolbar (Board.svelte makes and moves the shapes);
  // this panel edits the selected shape and the drawing's pen, and keeps the undo history.
  // The parent reads ui.draw.shapes, and after each generation puts the hub's answer in ui.draw:
  // boxes (each shape's extent, for picking text), sent (the shapes those were for), hints.
  import { untrack } from "svelte";
  import { live, ui, act, drawActions } from "./live.svelte.js";
  import { api } from "./api.js";

  let { shapes = [], pen = $bindable() } = $props();

  // ---- the drawing's pen
  const penTypes = $derived(live.penTypes ?? {});
  function setType(t) {
    pen.type = t;
    const k = penTypes[t];
    if (k) Object.assign(pen, { width: k.width, bleed: k.bleed, ...(k.color ? { color: k.color } : {}) });
  }
  const eff = $derived(penTypes[pen?.type] ?? pen); // a named pen: its preset as it is now
  // the line it leaves: nib + bleed, wider when slower (hub/config.py pen_line_width)
  // the line a pen leaves at this speed (mm/s): as hub/config.py pen_line_width, bleed measured at 30 mm/s
  const lineOf = (width, bleed, speed) => +width + +(bleed || 0) * Math.min(2, Math.max(0.5, Math.sqrt(30 / Math.max(+speed || 30, 1))));
  const speed = $derived(+pen?.speed || +eff?.speed || live.settings?.speeds?.draw || 30);
  const penLine = $derived(eff ? lineOf(eff.width, eff.bleed, speed) : 0.45);
  // the kind of pen whose line comes nearest to w mm
  function nearestPen(w) {
    let best = null;
    for (const [k, t] of Object.entries(penTypes)) {
      const l = lineOf(t.width, t.bleed, speed);
      if (!best || Math.abs(l - w) < Math.abs(best.line - w)) best = { key: k, label: t.label, line: l };
    }
    return best;
  }

  // ---- fonts (from the hub: single-stroke ones, and outline ones for display, signwriting, script)
  let fonts = $state(live.fonts ?? []);
  $effect(() => {
    if (!fonts.length) api.get("/api/fonts").then((f) => (fonts = live.fonts = f)).catch(() => {});
  });
  const groups = $derived([...new Set(fonts.map((f) => f.group))]);
  const fontOf = (k) => fonts.find((f) => f.key === k);

  // ---- ui.draw: what the board edits
  $effect(() => {
    const start = untrack(() => $state.snapshot(shapes)); // once: the parent hands back what it's given
    ui.draw = { tool: start.length ? "select" : "line", shapes: start, sel: null, selected: [],
      boxes: [], sent: [], hints: [], dragging: false, textSize: 6, font: "sans", editText: 0 };
    Object.assign(drawActions, { undo: undoIt, redo: redoIt, remove, duplicate }); // the board's toolbar
    return () => {
      for (const k of Object.keys(drawActions)) delete drawActions[k];
      ui.draw = null;
    };
  });
  const d = $derived(ui.draw);
  const sel = $derived(d?.selected.length === 1 ? d.shapes[d.sel] : null);
  const hint = $derived(d?.selected.length === 1 ? d.hints?.[d.sel] : null);

  // ---- undo / redo: a snapshot whenever a change is finished (not at every step of a drag)
  let undo = [], redo = [], last = untrack(() => JSON.stringify(shapes)), restoring = false;
  $effect(() => {
    if (!d) return;
    const now = JSON.stringify(d.shapes);
    if (d.dragging || now === last) return;
    if (!restoring) {
      undo.push(last);
      if (undo.length > 200) undo.shift();
      redo = [];
    }
    restoring = false;
    last = now;
    d.canUndo = undo.length > 0;
    d.canRedo = redo.length > 0;
  });
  function step(from, to) {
    if (!from.length) return;
    to.push(last);
    restoring = true;
    d.shapes = JSON.parse(from.pop());
    select(d, []);
  }
  const undoIt = () => step(undo, redo);
  const redoIt = () => step(redo, undo);
  function shift(c, dx, dy) {
    if (c.type === "line") Object.assign(c, { x1: c.x1 + dx, y1: c.y1 + dy, x2: c.x2 + dx, y2: c.y2 + dy });
    else if (c.type === "ellipse") Object.assign(c, { cx: c.cx + dx, cy: c.cy + dy });
    else if (c.type === "path") c.points = c.points.map(([x, y]) => [x + dx, y + dy]);
    else Object.assign(c, { x: c.x + dx, y: c.y + dy });
    return c;
  }
  function remove() {
    if (d.sel == null) return;
    for (const i of [...d.selected].reverse()) d.shapes.splice(i, 1);
    select(d, []);
  }
  function duplicate() {
    const groups = new Map();
    const first = d.shapes.length;
    for (const i of d.selected) {
      const copy = shift($state.snapshot(d.shapes[i]), 5, 5);
      if (copy.group) {
        if (!groups.has(copy.group)) groups.set(copy.group, nextGroup(d));
        copy.group = groups.get(copy.group);
      }
      d.shapes.push(copy);
    }
    select(d, d.selected.map((_, k) => first + k));
  }
  function group() {
    const id = nextGroup(d);
    for (const i of d.selected) d.shapes[i].group = id;
  }
  function ungroup() {
    for (const i of d.selected) delete d.shapes[i].group;
    select(d, []);

  }
  function onKey(e) {
    if (!d || e.target.closest?.("input, textarea, select")) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "z") (e.preventDefault(), e.shiftKey ? redoIt() : undoIt());
    else if (mod && e.key.toLowerCase() === "y") (e.preventDefault(), redoIt());
    else if (mod && e.key.toLowerCase() === "d") (e.preventDefault(), duplicate());
    else if (e.key === "Delete" || e.key === "Backspace") (e.preventDefault(), remove());
    else if (e.key === "Escape") select(d, []), (d.tool = "select");
    else if (e.key.startsWith("Arrow") && d.selected.length) {
      e.preventDefault();
      const k = e.shiftKey ? 5 : 0.5;
      for (const i of d.selected) shift(d.shapes[i], e.key === "ArrowLeft" ? -k : e.key === "ArrowRight" ? k : 0, e.key === "ArrowUp" ? -k : e.key === "ArrowDown" ? k : 0);
    } else if (!mod && !e.altKey) {
      const t = { v: "select", l: "line", r: "rect", e: "ellipse", f: "path", t: "text" }[e.key.toLowerCase()];
      if (t) d.tool = t;
    }
  }

  // a new text box: put the cursor in its text, all selected, ready to type over "Text"
  let textBox = $state();
  $effect(() => {
    if (d?.editText && textBox) {
      const box = textBox; // after the click that made it has finished (it would take the focus back)
      setTimeout(() => (box.focus(), box.select()), 30);
    }
  });
  // lettering settings carry over to the next text box
  $effect(() => {
    if (sel?.type === "text") {
      d.textSize = +sel.size || 6;
      d.font = sel.font;
    }
  });

  // ---- how the selected shape is drawn
  const isOutlineText = $derived(sel?.type === "text" && fontOf(sel.font)?.kind === "outline");
  const closed = $derived(sel && (sel.type === "rect" || sel.type === "ellipse" || isOutlineText));
  const modes = $derived(
    !sel ? [] : [
      ["line", isOutlineText ? "Outline" : sel.type === "text" ? "As written" : "Line"],
      ["fill", "Filled in"],
      ["hatch", "Hatched"],
      ...(isOutlineText ? [["single", "Single line"]] : []),
    ],
  );
  // the pen that suits this lettering
  const advice = $derived.by(() => {
    if (sel?.type !== "text") return null;
    const size = +sel.size || 6;
    const mode = sel.mode || "line";
    if (!isOutlineText) {
      if (mode !== "line" || +sel.weight) return null;
      // single-stroke print looks right with a line about a tenth of the capital height
      const want = Math.round(size * 0.1 * 20) / 20;
      const n = nearestPen(want);
      return { want, n, text: `For print-like letters ${size} mm tall, a line about ${want} mm.` };
    }
    const t = hint?.stroke_mm;
    if (mode === "single" && t) {
      const n = nearestPen(t);
      return { want: Math.round(t * 20) / 20, n, text: `Its letters are about ${t.toFixed(1)} mm thick: a pen that wide draws each stroke in one line.` };
    }
    if (mode === "fill" || mode === "hatch")
      return { text: mode === "fill" ? "Filled in with rows your pen's line apart; a broader pen fills it faster." : "Hatched rows; set the gap below." };
    return { text: t ? `Draws the letters' outlines (they're about ${t.toFixed(1)} mm thick). Try Filled in or Single line.` : "Draws the letters' outlines." };
  });
  const num = (v) => Math.round(+v * 10) / 10;
  function toggleFeature(tag, on) {
    const now = new Set(sel.features ?? []);
    on ? now.add(tag) : now.delete(tag);
    sel.features = [...now];
  }
</script>

<svelte:window onkeydown={onKey} />

{#if d}
  {#if d.selected.length > 1}
    <div class="row wrap">
      <strong>{d.selected.length} shapes selected</strong>
      <button disabled={d.shapes[d.sel].group && d.selected.every(i => d.shapes[i].group === d.shapes[d.sel].group)} onclick={group}>Group</button>
      <button disabled={!d.selected.some(i => d.shapes[i].group)} onclick={ungroup}>Ungroup</button>
    </div>
  {/if}
  {#if sel}
    <div class="selbox">
      <strong class="small">{{ line: "Line", rect: "Rectangle", ellipse: "Ellipse", path: "Freehand line", text: "Lettering" }[sel.type]}</strong>
      {#if sel.type === "text"}
        <textarea bind:this={textBox} rows="2" bind:value={sel.text} placeholder="Type the text"></textarea>
        <div class="grid2">
          <label for="tf">Font</label>
          <select id="tf" bind:value={sel.font}>
            {#each groups as g}
              <optgroup label={g}>{#each fonts.filter((f) => f.group === g) as f}<option value={f.key}>{f.label}</option>{/each}</optgroup>
            {/each}
          </select>
          <label for="ts" title="the height of a capital letter">Letter height (mm)</label>
          <input id="ts" type="number" step="0.5" min="1" bind:value={sel.size} />
          <label for="tk" title="extra space between letters (negative: closer)">Letter spacing (mm)</label>
          <input id="tk" type="number" step="0.1" placeholder="0" bind:value={sel.track} />
          {#if String(sel.text ?? "").includes("\n")}
            <label for="tl" title="from one line to the next, as a multiple of the letter height">Line spacing (×)</label>
            <input id="tl" type="number" step="0.1" min="0.8" placeholder="1.6" bind:value={sel.leading} />
          {/if}
          <label for="ta">Align</label>
          <select id="ta" bind:value={sel.align}><option value="left">left</option><option value="centre">centre</option><option value="right">right</option></select>
          <label for="tx">Start (x, y)</label>
          <div class="row"><input id="tx" type="number" step="0.5" value={sel.x} onchange={(e) => (sel.x = num(e.target.value))} /><input type="number" step="0.5" value={sel.y} onchange={(e) => (sel.y = num(e.target.value))} /></div>
        </div>
        {@const ff = fontOf(sel.font)}
        <div class="row wrap feats">
          {#if ff?.kerns}
            <label class="small" title="space each pair of letters by its shape (To, AV, LT...)"><input type="checkbox"
              checked={sel.kern !== false} onchange={(e) => (sel.kern = e.target.checked)} /> Kerning</label>
          {/if}
          {#each ff?.features ?? [] as ft (ft.tag)}
            <label class="small" title={ft.letters ? `changes ${ft.letters}` : ""}><input type="checkbox" checked={sel.features?.includes(ft.tag)}
              onchange={(e) => toggleFeature(ft.tag, e.target.checked)} /> {ft.label}{#if ft.letters}{" "}<span class="muted">({ft.letters})</span>{/if}</label>
          {/each}
        </div>
        {#if ff?.joins && +sel.track}<p class="warn small">Letter spacing pulls this font's joined-up letters apart.</p>{/if}
      {:else if sel.type === "line"}
        <div class="grid2">
          <label for="l1">From (x, y)</label>
          <div class="row"><input id="l1" type="number" step="0.5" value={sel.x1} onchange={(e) => (sel.x1 = num(e.target.value))} /><input type="number" step="0.5" value={sel.y1} onchange={(e) => (sel.y1 = num(e.target.value))} /></div>
          <label for="l2">To (x, y)</label>
          <div class="row"><input id="l2" type="number" step="0.5" value={sel.x2} onchange={(e) => (sel.x2 = num(e.target.value))} /><input type="number" step="0.5" value={sel.y2} onchange={(e) => (sel.y2 = num(e.target.value))} /></div>
        </div>
      {:else if sel.type === "rect"}
        <div class="grid2">
          <label for="r1">Top-left (x, y)</label>
          <div class="row"><input id="r1" type="number" step="0.5" value={sel.x} onchange={(e) => (sel.x = num(e.target.value))} /><input type="number" step="0.5" value={sel.y} onchange={(e) => (sel.y = num(e.target.value))} /></div>
          <label for="r2">Width × height</label>
          <div class="row"><input id="r2" type="number" step="0.5" min="0" value={sel.w} onchange={(e) => (sel.w = Math.abs(num(e.target.value)))} /><input type="number" step="0.5" min="0" value={sel.h} onchange={(e) => (sel.h = Math.abs(num(e.target.value)))} /></div>
        </div>
      {:else if sel.type === "ellipse"}
        <div class="grid2">
          <label for="e1">Centre (x, y)</label>
          <div class="row"><input id="e1" type="number" step="0.5" value={sel.cx} onchange={(e) => (sel.cx = num(e.target.value))} /><input type="number" step="0.5" value={sel.cy} onchange={(e) => (sel.cy = num(e.target.value))} /></div>
          <label for="e2">Width × height</label>
          <div class="row"><input id="e2" type="number" step="0.5" min="0" value={sel.rx * 2} onchange={(e) => (sel.rx = Math.abs(num(e.target.value)) / 2)} /><input type="number" step="0.5" min="0" value={sel.ry * 2} onchange={(e) => (sel.ry = Math.abs(num(e.target.value)) / 2)} /></div>
        </div>
      {:else}
        <p class="muted small">{sel.points.length} points</p>
      {/if}

      <div class="grid2">
        <label for="dm">Draw it</label>
        <select id="dm" value={sel.mode || "line"} onchange={(e) => (sel.mode = e.target.value)}>
          {#each modes as [k, label]}<option value={k}>{label}</option>{/each}
        </select>
        {#if (sel.mode || "line") === "line" || !closed}
          <label for="dw" title="paint the line this wide (empty: just the pen's own line)">Thickness (mm)</label>
          <input id="dw" type="number" step="0.5" min="0" placeholder="pen" bind:value={sel.weight} />
        {/if}
        {#if sel.mode === "hatch"}
          <label for="dsp2">Gap between rows (mm)</label>
          <input id="dsp2" type="number" step="0.1" min="0.2" placeholder={String(Math.round(penLine * 2 * 10) / 10)} bind:value={sel.spacing} />
        {/if}
      </div>
      {#if advice}
        <p class="advice small">{advice.text}
          {#if advice.n}Nearest: <strong>{advice.n.label}</strong> ({advice.n.line.toFixed(2)} mm){#if pen?.type !== advice.n.key}{" "}<button
              class="link" onclick={() => setType(advice.n.key)}>use it</button>{/if}.
            {#if Math.abs(penLine - advice.want) > advice.want * 0.35}Yours draws {penLine.toFixed(2)} mm.{/if}{/if}
        </p>
      {/if}
      <p class="muted small">Arrow keys nudge it 0.5 mm (Shift: 5 mm). Sizes are in mm.</p>
    </div>
  {:else if d.shapes.length}
    <p class="muted small">{d.shapes.length} shape{d.shapes.length === 1 ? "" : "s"}. Select one on the board to change it.</p>
  {:else}
    <p class="muted small">Pick a tool from the bar on the board and draw.</p>
  {/if}

  {#if pen}
    <div class="grid2 penrow">
      <label for="dpen">Drawing pen</label>
      <div class="row">
        <select id="dpen" value={pen.type || ""} onchange={(e) => setType(e.target.value)}>
          <optgroup label="Kinds of pen">{#each Object.entries(penTypes).filter(([, t]) => t.builtin) as [k, t]}<option value={k}>{t.label}</option>{/each}</optgroup>
              {#if Object.values(penTypes).some((t) => !t.builtin)}<optgroup label="Your pens">{#each Object.entries(penTypes).filter(([, t]) => !t.builtin) as [k, t]}<option value={k}>{t.label}</option>{/each}</optgroup>{/if}
          <option value="">Other</option>
        </select>
        <input type="color" title="pen colour" bind:value={pen.color} />
      </div>
      {#if !pen.type}
        <label for="dnib">Nib width (mm)</label><input id="dnib" type="number" step="0.05" min="0.05" bind:value={pen.width} />
        <label for="dbl">Bleed (mm)</label><input id="dbl" type="number" step="0.05" min="0" bind:value={pen.bleed} />
        <label for="dsp">Speed (mm/s)</label><input id="dsp" type="number" step="1" min="1" placeholder={String(live.settings?.speeds?.draw ?? 30)} bind:value={pen.speed} />
      {/if}
    </div>
  {/if}
{/if}

<style>
  .selbox {
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 6px 8px;
    margin: 6px 0;
    background: var(--panel);
  }
  textarea {
    width: 100%;
    font: inherit;
    border: 1px solid var(--line);
    border-radius: 4px;
    padding: 4px 6px;
    margin: 4px 0 6px;
    resize: vertical;
  }
  .grid2 .row input,
  .grid2 > input {
    width: 84px;
  }
  .grid2 > select {
    max-width: none;
  }
  .feats {
    gap: 4px 12px;
    margin: 4px 0;
  }
  .advice {
    background: var(--accent-soft);
    border-radius: 4px;
    padding: 4px 6px;
    margin: 4px 0;
  }
  .link {
    border: none;
    background: none;
    padding: 0 2px;
    color: var(--accent);
    cursor: pointer;
    text-decoration: underline;
  }
  .penrow {
    margin-top: 8px;
  }
  input[type="color"] {
    width: 34px;
    height: 30px;
    padding: 1px;
    border-radius: 4px;
    flex: none;
  }
</style>
