<script>
  // Pen presets (Settings): the built-in kinds of pen, with sane defaults you can change (and reset),
  // and your own pens by brand and model, each based on a kind. A preset is an ink profile that every
  // job using it follows (hub/config.py pen_presets).
  import { US_PER_DEG } from "./geom.js";
  import { live, act } from "./live.svelte.js";
  import { api } from "./api.js";

  const pens = $derived(live.penTypes ?? {});
  const builtins = $derived(Object.entries(pens).filter(([, v]) => v.builtin));
  const mine = $derived(Object.entries(pens).filter(([, v]) => !v.builtin));
  let editing = $state(null); // {key, isNew, v: {...fields}}
  const lineOf = (v) => +v.width + +(v.bleed || 0);

  function edit(key) {
    editing = { key, isNew: false, v: { ...pens[key] } };
    loadLegend(key);
  }

  // ---- the test card: print it, then read it back here (each mark stands for a value: the legend)
  let legend = $state(null);
  async function loadLegend(key) {
    legend = null;
    legend = await api.get(`/api/pens/${key}/testcard`).catch(() => null);
  }
  async function printCard() {
    const r = await act(() => api.post(`/api/pens/${editing.key}/testcard`, {}), "Test card saved: print it from Jobs");
    if (r) legend = r.legend;
  }
  const near = (a, b) => Math.abs(+a - +b) < 0.01;
  function addPen(baseKey = "fineliner") {
    const b = pens[baseKey] ?? {};
    editing = { key: "", isNew: true, v: { ...b, label: "", base: baseKey, color: b.color ?? "" } };
  }
  function duplicate(key) {
    const v = pens[key];
    editing = { key: "", isNew: true, v: { ...v, label: `${v.label} (copy)`, base: v.base || key } };
  }
  // a new pen's defaults come from the kind it's based on
  function rebase(k) {
    const b = pens[k];
    if (!b) return;
    const { label, color } = editing.v;
    editing.v = { ...b, label, color: color || b.color || "", base: k };
  }
  const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
  async function save() {
    const v = editing.v;
    if (!v.label?.trim()) return;
    let key = editing.key;
    if (editing.isNew) {
      key = slug(v.label) || "pen";
      while (pens[key]) key = `${key}-2`;
    }
    const r = await act(() => api.put(`/api/pens/${key}`, v), "Pen saved");
    if (r) editing = null;
  }
  // see this pen's lift on the plotter (its unsaved value too); the pen stays up at that height
  const tryLift = (v) => act(() => api.post("/api/plotter/lift-extra", { extra: +v.lift || 0 }), "Pen lifted");
  async function remove(key) {
    const v = pens[key];
    if (v.builtin) {
      if (!confirm(`Put ${v.label} back to its usual settings?`)) return;
      await act(() => api.del(`/api/pens/${key}`), "Back to its usual settings");
    } else {
      if (!confirm(`Delete ${v.label}? Jobs that use it keep drawing with what it was.`)) return;
      await act(() => api.del(`/api/pens/${key}`), "Pen deleted");
    }
    editing = null;
  }
</script>

{#snippet row(key, v)}
  <li>
    <button class="pick" class:on={editing?.key === key} onclick={() => edit(key)}>
      <span class="sw" style="background:{v.color || '#232629'}"></span>
      <span class="grow">{v.label}{#if v.changed}<span class="muted small"> · changed</span>{/if}</span>
      <span class="muted small">{(+v.width).toFixed(2)} mm{+v.bleed ? ` + ${v.bleed}` : ""}{v.one_way ? " · one way" : ""}{v.cross === false ? " · no crossing" : ""}{+v.lift ? ` · lifts +${v.lift}` : ""}</span>
    </button>
  </li>
{/snippet}

<section>
  <h3>Pens</h3>
  <p class="muted small">Each kind of pen draws by its own rules: how wide its line is, how much it bleeds, how close its
    lines may be. Change these to suit your pens, or add your own brands.</p>
  <ul class="pens">
    {#each builtins as [k, v] (k)}{@render row(k, v)}{/each}
  </ul>
  {#if mine.length}
    <h4 class="small muted">Your pens</h4>
    <ul class="pens">
      {#each mine as [k, v] (k)}{@render row(k, v)}{/each}
    </ul>
  {/if}
  <div class="row"><button onclick={() => addPen()}>+ Add a pen</button></div>

  {#if editing}
    {@const v = editing.v}
    <div class="editor">
      <div class="grid2">
        <label for="pl">Name</label>
        <input id="pl" bind:value={v.label} placeholder="e.g. Staedtler pigment liner 0.3" disabled={pens[editing.key]?.builtin} />
        {#if !pens[editing.key]?.builtin}
          <label for="pb">Based on</label>
          <select id="pb" value={v.base} onchange={(e) => rebase(e.target.value)}>
            {#each builtins as [k, b]}<option value={k}>{b.label}</option>{/each}
          </select>
        {/if}
        <label for="pc">Usual colour</label>
        <div class="row">
          <input id="pc" type="color" value={v.color || "#232629"} oninput={(e) => (v.color = e.target.value)} />
          {#if v.color}<button class="link" onclick={() => (v.color = "")}>none</button>{/if}
        </div>
        <label for="pw" title="the line the nib draws on paper">Nib width (mm)</label>
        <input id="pw" type="number" step="0.05" min="0.05" bind:value={v.width} />
        <label for="pbl" title="how much wider the ink spreads at the normal speed; more when it moves slower">Bleed (mm)</label>
        <input id="pbl" type="number" step="0.05" min="0" bind:value={v.bleed} />
        <label for="pf" title="its own drawing speed; empty: the speed in Settings">Speed (mm/s)</label>
        <input id="pf" type="number" step="1" min="1" placeholder={String(live.settings?.speeds?.draw ?? 30)} bind:value={v.speed} />
        <label for="pd" title="the blot it leaves where it touches down (shown in the preview)">Blot on landing (mm)</label>
        <input id="pd" type="number" step="0.05" min="0" bind:value={v.dot} />
        <label for="pg" title="the least clear paper left between neighbouring lines; hatching and fills are spaced to keep it">Gap between lines (mm)</label>
        <input id="pg" type="number" step="0.05" min="0" bind:value={v.gap} />
        <label for="pdry" title="how long the ink takes to dry; above 0, rows next to each other are drawn apart (every other row first)">Drying time (s)</label>
        <input id="pdry" type="number" step="0.5" min="0" bind:value={v.dry} />
        <label for="plift" title="for holders that need more clearance: how much further the pen lift turns for this pen than the usual up position, in degrees (0 = the usual height)">Extra lift (°)</label>
        <div class="row">
          <input id="plift" type="number" step="0.5" min="0" max="54" value={Math.round(((+v.lift || 0) / US_PER_DEG) * 10) / 10}
            oninput={(e) => (v.lift = Math.round((+e.target.value || 0) * US_PER_DEG))} />
          <button title="lift the pen to this height now, to check its clearance (it stays there until a job sets the next pen's)" onclick={() => tryLift(v)}>Try</button>
        </div>
      </div>
      <div class="suits">
        <span class="small">Suits</span>
        <div class="chips">
          <button class:on={!v.papers?.length} title="any paper: no warnings" onclick={() => (v.papers = [])}>any paper</button>
          {#each Object.entries(live.media ?? {}) as [k, m]}
            <button class:on={v.papers?.includes(k)} title={m.label} onclick={() => (v.papers = v.papers?.includes(k) ? v.papers.filter((x) => x !== k) : [...(v.papers ?? []), k])}>{m.label.replace(/ \(.*\)/, "")}</button>
          {/each}
        </div>
        <span class="muted small">Printing it on anything else gets a warning first.</span>
      </div>
      <label class="small"><input type="checkbox" bind:checked={v.wet} /> Wet tip (felt, gel, marker): its ink can bleed into other pens' lines</label>
      <label class="small"><input type="checkbox" bind:checked={v.solvent} /> Solvent ink (alcohol, paint): lifts what's under it, so it goes down before other pens</label>
      <label class="small"><input type="checkbox" bind:checked={v.cross} /> Lines may cross (off: no cross-hatching, wet ink would lift)</label>
      <label class="small"><input type="checkbox" bind:checked={v.one_way} /> Draw rows one way only (for nibs that lay ink differently each way)</label>
      <p class="muted small">Draws a line about {lineOf(v).toFixed(2)} mm wide at the normal speed.</p>
      {#if !editing.isNew}
        <div class="card">
          <div class="row">
            <strong class="small grow">Test card</strong>
            <button title="an A5 landscape sheet of tests, drawn with this pen as saved" onclick={printCard}>Print a test card</button>
          </div>
          {#if legend}
            <p class="muted small">Plot it on <strong>80 gsm printer paper</strong> (A5 landscape, from the Queue) with this pen, then pick
              what you see: other papers are worked out from that when you print. It's drawn with the settings as saved:
              save first if you've changed them.</p>
            <div class="read">
              <span class="small">1 speed: the cleanest wave</span>
              <div class="chips">
                {#each legend.speeds as sp}
                  <button class:on={near(v.speed || legend.speed, sp) && v.speed !== ""} onclick={() => (v.speed = sp)}>{sp}</button>
                {/each}
                <button class:on={v.speed === ""} title="use the speed in Settings" onclick={() => (v.speed = "")}>usual</button>
              </div>
              <span class="small">2 landing: how wide the blot on the first tap is</span>
              <div class="chips">
                {#each [0, 0.1, 0.2, 0.4, 0.6, 1.0, 1.5] as d}
                  <button class:on={near(v.dot, d)} onclick={() => (v.dot = d)}>{d ? `${d} mm` : "none"}</button>
                {/each}
              </div>
              <span class="small">3 heaviness: the densest patch whose lines stay apart</span>
              <div class="chips">
                {#each legend.heaviness as hv}
                  <button class:on={near(v.gap, hv.gap)} title="gap {hv.gap} mm" onclick={() => (v.gap = hv.gap)}>{hv.mark} <span class="muted">{hv.gap}</span></button>
                {/each}
              </div>
              <span class="small">4 laying</span>
              <div class="chips">
                <button class:on={!v.one_way} onclick={() => (v.one_way = false)}>a looks as good as b</button>
                <button class:on={v.one_way} onclick={() => (v.one_way = true)}>b is better (one way)</button>
              </div>
              <div class="chips">
                <button class:on={v.cross} onclick={() => (v.cross = true)}>c is fine</button>
                <button class:on={!v.cross} onclick={() => (v.cross = false)}>c smeared (no crossing)</button>
              </div>
              <div class="chips">
                <button class:on={!+v.dry} onclick={() => (v.dry = 0)}>d same as b</button>
                <button class:on={+v.dry > 0} onclick={() => (v.dry = +v.dry > 0 ? v.dry : 3)}>d is cleaner (needs drying time)</button>
              </div>
            </div>
            <p class="muted small">Then Save. Its jobs use the new settings the next time they're made or edited.</p>
          {/if}
        </div>
      {/if}
      <div class="row">
        <button class="primary" disabled={!v.label?.trim()} onclick={save}>Save</button>
        {#if !editing.isNew}<button onclick={() => duplicate(editing.key)}>Duplicate</button>{/if}
        {#if !editing.isNew && (!pens[editing.key]?.builtin || pens[editing.key]?.changed)}
          <button class="danger" onclick={() => remove(editing.key)}>{pens[editing.key]?.builtin ? "Reset" : "Delete"}</button>
        {/if}
        <button onclick={() => (editing = null)}>Cancel</button>
      </div>
    </div>
  {/if}
</section>

<style>
  .pens {
    list-style: none;
    padding: 0;
    margin: 6px 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .pick {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    text-align: left;
    padding: 5px 8px;
  }
  .pick.on {
    border-color: var(--accent);
    background: var(--accent-soft);
  }
  .sw {
    width: 12px;
    height: 12px;
    border-radius: 3px;
    border: 1px solid rgba(0, 0, 0, 0.2);
    flex: none;
  }
  h4 {
    margin: 8px 0 2px;
    font-weight: 600;
  }
  .editor {
    border: 1px solid var(--accent);
    border-radius: 6px;
    padding: 8px;
    margin: 6px 0;
    background: var(--panel);
  }
  .editor label.small {
    display: block;
    margin: 4px 0;
  }
  .grid2 > input,
  .grid2 > select {
    max-width: 200px;
  }
  .grid2 > input[type="number"] {
    width: 90px;
  }
  input[type="color"] {
    width: 34px;
    height: 28px;
    padding: 1px;
  }
  .suits {
    margin: 6px 0;
  }
  .card {
    border-top: 1px solid var(--line);
    margin-top: 8px;
    padding-top: 6px;
  }
  .read {
    display: grid;
    gap: 3px;
    margin: 4px 0;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 3px;
    margin-bottom: 4px;
  }
  .chips button {
    padding: 2px 8px;
    font-size: 12px;
  }
  .chips button.on {
    background: var(--accent);
    border-color: var(--accent);
    color: white;
  }
  .chips button.on .muted {
    color: rgba(255, 255, 255, 0.8);
  }
  .link {
    border: none;
    background: none;
    color: var(--accent);
    cursor: pointer;
    padding: 0 4px;
  }
</style>
