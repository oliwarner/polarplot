<script>
  // A drawing made on a blank page (hub/drawing.py): the paper, the shapes (DrawLayer: made and moved
  // on the board), and saving it as a job.
  import { live, ui, act, setPreview, fmtTime } from "./live.svelte.js";
  import { api } from "./api.js";
  import DrawLayer from "./DrawLayer.svelte";
  import PeakMap from "./PeakMap.svelte";

  let { paper, editJob = null, onSaved, onCancel } = $props();

  const doc0 = editJob?.source?.doc;
  let name = $state(editJob?.name ?? "");
  let pen = $state(doc0?.pen ?? { type: "fineliner", width: 0.4, bleed: 0.05, speed: "", color: "#232629", name: "",
    ...(live.settings?.last_pen ? { type: live.settings.last_pen.type ?? "fineliner", width: live.settings.last_pen.width ?? 0.4,
      bleed: live.settings.last_pen.bleed ?? 0, speed: live.settings.last_pen.speed ?? "", color: live.settings.last_pen.color ?? "#232629" } : {}) });
  let gen = $state(null);
  let busy = $state(false);

  // the page: its paper on the board; the shapes themselves are in ui.draw (DrawLayer)
  $effect(() => {
    ui.jobId = null;
    ui.draggable = false;
    setPreview(null, "", { x: 0, y: 0 }, { ...(editJob?.paper ?? paper), thickness: editJob?.paper?.thickness ?? paper?.thickness ?? 0 });
    ui.view = "paper";
    return () => setPreview(null);
  });
  const d = $derived(ui.draw);

  let trails = $state(12);
  let twist = $state("gentle");
  function addSwoosh() {
    const phase = Math.random() * 2 * Math.PI;
    const tilt = Math.random() * 2 * Math.PI;
    const loops = twist === "gentle" ? 2 : 3;
    const { w, h } = ui.paper;
    const paths = [];
    for (let i = 0; i < trails; i++) {
      const drift = i / (trails - 1) - 0.5;
      const points = [];
      for (let j = 0; j < 180; j++) {
        const t = j * Math.PI / 90;
        const x = 0.31 * Math.sin(t + drift) + 0.14 * Math.sin(loops * t + phase);
        const y = 0.30 * Math.sin(loops * t + tilt + drift) + 0.15 * Math.cos(t - drift);
        points.push([+(w * (0.5 + x)).toFixed(2), +(h * (0.5 + y)).toFixed(2)]);
      }
      points.push([...points[0]]);
      paths.push({ type: "path", points });
    }
    d.shapes.push(...paths);
    d.sel = null;
    d.tool = "select";
  }

  // ---- regenerate on the hub whenever the drawing or pen changes (quickly: drawings are small)
  let timer, seq = 0;
  $effect(() => {
    if (!d) return;
    const key = JSON.stringify(d.shapes) + JSON.stringify(pen) + (d.dragging ? "" : "!");
    void key;
    clearTimeout(timer);
    timer = setTimeout(regenerate, d.dragging ? 300 : 120);
    return () => clearTimeout(timer);
  });
  async function regenerate() {
    const shapes = $state.snapshot(d.shapes);
    const n = ++seq;
    if (!shapes.length) {
      gen = null;
      setPreview(null, "", { x: 0, y: 0 });
      d.boxes = [];
      return;
    }
    busy = true;
    const r = await act(() => api.post("/api/draw", { doc: { shapes, pen: $state.snapshot(pen) }, paper: $state.snapshot(ui.paper) }));
    if (n !== seq || !ui.draw) return;
    busy = false;
    if (!r) return;
    gen = r;
    Object.assign(ui.draw, { boxes: r.boxes, hints: r.hints, sent: shapes });
    setPreview(r.preview, r.preview_id);
  }

  // ---- paper (blank page: only the size; where it goes on the board is set at Start)
  function preset(nm) {
    const size = live.papers[nm];
    ui.paper = { ...ui.paper, preset: nm, ...(size ? { w: size[0], h: size[1], thickness: 0 } : {}) };
  }

  const outside = $derived.by(() => {
    const p = ui.paper, b = ui.preview?.bbox;
    return !!(p && b && (b[0] < -0.5 || b[1] < -0.5 || b[2] > p.w + 0.5 || b[3] > p.h + 0.5));
  });
  const canSave = $derived(!!gen && !busy && !!d?.shapes.length);
  async function save() {
    const body = { name: name || "drawing", offset: { x: 0, y: 0 }, paper: $state.snapshot(ui.paper), preview_id: gen.preview_id };
    let job;
    if (editJob) job = await act(() => api.put(`/api/jobs/${editJob.id}/program`, body), "Drawing updated");
    else job = await act(() => api.post("/api/jobs", { ...body }), "Saved: press Print… when the paper's ready");
    if (job) onSaved?.(job);
  }
  const num = (v) => Math.round(+v * 10) / 10;
</script>

{#if editJob}
  <p class="editing">Editing <strong>{editJob.name}</strong> ({editJob.state}). Saving replaces its drawing.</p>
{/if}
<div class="row">
  <input class="name grow" bind:value={name} placeholder="Drawing name" />
  <button onclick={() => onCancel?.()}>Cancel</button>
</div>

{#if ui.paper}
  <section>
    <div class="grid2">
      <label for="dpp">Paper</label>
      <select id="dpp" value={ui.paper.preset} onchange={(e) => preset(e.target.value)}>
        {#each Object.keys(live.papers) as nm}<option value={nm}>{nm}</option>{/each}
      </select>
      {#if ui.paper.preset === "Custom"}
        <label for="dpw">Width × height</label>
        <div class="row"><input id="dpw" type="number" bind:value={ui.paper.w} /><input type="number" bind:value={ui.paper.h} /></div>
        <label for="dpt">Thickness (mm)</label>
        <input id="dpt" type="number" step="1" min="0" value={ui.paper.thickness ?? 0} oninput={(e) => (ui.paper.thickness = Math.max(0, +e.target.value || 0))} />
      {/if}
    </div>
  </section>
{/if}

<section>
  <h3>Drawing</h3>
  <details>
    <summary>Swoosh generator</summary>
    <div class="row wrap">
      <label>Lines <select bind:value={trails}>{#each [6, 12, 24] as n}<option value={n}>{n}</option>{/each}</select></label>
      <label>Twist <select bind:value={twist}><option value="gentle">Gentle</option><option value="tight">Tight</option></select></label>
      <button disabled={!d || !(ui.paper?.w > 0 && ui.paper?.h > 0)} onclick={addSwoosh}>Add swoosh</button>
    </div>
  </details>
  <PeakMap paper={ui.paper} drawing={d} />
  <DrawLayer shapes={doc0?.shapes ?? []} bind:pen />
</section>

{#if d}
  <section>
    {#if ui.preview}
      <p class="muted small">{ui.preview.strokes.length} strokes · {(ui.preview.draw_len / 1000).toFixed(2)} m of line · about {fmtTime(ui.preview.total)}</p>
    {/if}
    {#if outside}<p class="warn small">Part of the drawing is off the paper.</p>{/if}
    <div class="row">
      {#if editJob}
        <button class="primary" disabled={!canSave} onclick={() => save()}>Save changes</button>
      {:else}
        <button class="primary" disabled={!canSave} onclick={() => save()}>Save</button>
      {/if}
      <button onclick={() => onCancel?.()}>Cancel</button>
    </div>
  </section>
{/if}

<style>
  .editing {
    background: var(--accent-soft);
    border: 1px solid var(--accent);
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 13px;
  }
  .name {
    font-weight: 600;
  }
  .grid2 .row input,
  .grid2 > input {
    width: 84px;
  }
</style>
