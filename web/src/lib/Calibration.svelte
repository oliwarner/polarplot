<script>
  // The 9-point calibration cycle (hub/calibration.py): the plotter draws a cross at each point of a
  // 3 × 3 grid, you measure where each one really is, and the fit corrects the motor positions and
  // the belt scale.
  import { live, act } from "./live.svelte.js";
  import { api } from "./api.js";

  $effect(() => {
    api.get("/api/calibration").then((c) => (live.calibration = c)).catch(() => {});
  });
  const c = $derived(live.calibration);
  const call = (a, body, ok) => act(async () => (live.calibration = await api.post(`/api/calibration/${a}`, body ?? {})), ok);
  const free = $derived(live.connected && live.spool.phase === "idle");
  const area = $derived.by(() => {
    const g = c?.grid ?? [];
    if (!g.length) return "";
    const xs = g.map((p) => p[0]),
      ys = g.map((p) => p[1]);
    return `${Math.min(...xs)}–${Math.max(...xs)} across, ${Math.min(...ys)}–${Math.max(...ys)} down`;
  });
  async function start() {
    if (!confirm("Start the calibration?\n\nThe plotter will move to 9 points and draw a small cross at each. Paper must cover the grid area, and the pen position must be right.")) return;
    await call("start");
  }
  const measured = (p, x, y) => call("measured", { name: p.name, x, y });
  const f = $derived(c?.fit);
  const before = $derived(c?.before ?? {});
  const fmtM = (m) => (m ? m.map((q) => `(${q[0]}, ${q[1]})`).join(" ") : "?");

  // The speed test: a short line per speed, top half before a fast workout and bottom half after.
  const t = $derived(c?.speed);
  const marking = $derived(c?.phase === "marking");
  const testing = $derived(t?.phase === "running");
  async function speedTest() {
    if (!confirm("Start the speed test?\n\nFor each speed the plotter draws half a short line, drives hard across the board, then comes back and draws the other half. It takes several minutes. Paper must cover the grid area, and the pen position must be right.")) return;
    await call("speedtest");
  }
</script>

<section>
  <h3>Calibration</h3>
  {#if !c || !c.points?.length || c.phase === "idle" || c.phase === "applied"}
    <p class="muted small">Corrects where the plotter thinks its motors are and how far a step moves the belt. The plotter
      draws a cross at 9 points, then you measure where each one really is, in mm from the board's left and top edges.
      You need paper over the area {area || "of the grid"} and the pen position set correctly first.</p>
    {#if c?.phase === "applied"}<p class="small">Applied {new Date(c.applied * 1000).toLocaleString()}: worst miss now {c.fit?.worst} mm.</p>{/if}
    {#if c?.error}<p class="warn small">Last run: {c.error}.</p>{/if}
    <div class="row">
      <button class="primary" disabled={!free || testing} onclick={start}>Start 9-point calibration</button>
      {#if !live.connected}<span class="muted small">the plotter isn't connected</span>
      {:else if live.spool.phase !== "idle"}<span class="muted small">a job is printing</span>{/if}
    </div>
  {:else if c.phase === "marking"}
    <p class="small">Drawing cross {Math.min(c.at + 1, c.points.length)} of {c.points.length}…</p>
    <button class="danger" onclick={() => call("cancel")}>Stop</button>
  {:else}
    {#if c.drift && (c.drift[0] || c.drift[1])}
      <p class="warn small">Back at the first point the motors were {c.drift[0]} and {c.drift[1]} steps off: steps were lost on
        the way, so these crosses can't be trusted. Check the current and the speed, then start again.</p>
    {:else}
      <p class="small">All {c.points.length} crosses drawn, and no steps were lost. Measure each cross's centre from the board's
        left and top edges (mm).</p>
    {/if}
    <table class="small">
      <thead><tr><th></th><th>aimed at</th><th>measured x</th><th>measured y</th>{#if f}<th>miss after</th>{/if}</tr></thead>
      <tbody>
        {#each c.points as p (p.name)}
          {@const m = f?.misses?.find((q) => q.name === p.name)}
          <tr>
            <td>{p.name}</td>
            <td class="muted">{p.cmd[0]}, {p.cmd[1]}</td>
            <td><input type="number" step="0.5" value={p.xy?.[0] ?? ""} onchange={(e) => measured(p, e.target.value, p.xy?.[1] ?? "")} /></td>
            <td><input type="number" step="0.5" value={p.xy?.[1] ?? ""} onchange={(e) => measured(p, p.xy?.[0] ?? "", e.target.value)} /></td>
            {#if f}<td>{m ? `${m.miss} mm` : ""}</td>{/if}
          </tr>
        {/each}
      </tbody>
    </table>
    <div class="row">
      <button disabled={c.points.filter((p) => p.xy).length < 5} onclick={() => call("fit")}>Fit</button>
      <button class="primary" disabled={!f || !free} onclick={() => call("apply", {}, "Calibration applied")}>Apply</button>
      <button onclick={() => call("cancel")}>Start over</button>
    </div>
    {#if f}
      <p class="small">
        Motors {fmtM(before.motors)} → <strong>{fmtM(f.motors)}</strong><br />
        Steps/mm {before.steps_per_mm} → <strong>{f.steps_per_mm}</strong><br />
        Worst miss {f.was_worst ?? "?"} mm before → <strong>{f.worst} mm</strong> after (RMS {f.rms} mm)
      </p>
      {#if f.worst > 3}<p class="warn small">Some points still miss by over 3 mm: check those measurements.</p>{/if}
    {/if}
  {/if}

  <h4>Speed test</h4>
  {#if testing}
    <p class="small">Testing {t.speeds[t.at] ?? t.speeds.at(-1)} mm/s ({Math.min(t.at + 1, t.speeds.length)} of {t.speeds.length})…</p>
    <button class="danger" onclick={() => call("cancel")}>Stop</button>
  {:else}
    <p class="muted small">Finds how fast this plotter can go without losing steps. For each speed it draws the top half of a
      short line, drives hard across the board at that speed, comes back slowly and draws the bottom half. Run it after
      calibrating, on paper over the grid area.</p>
    {#if t?.error}<p class="warn small">Last run: {t.error}.</p>{/if}
    {#if t?.results?.length}
      <p class="small">The lines go left to right from the slowest. A straight, unbroken line means nothing slipped; a
        sideways jog or a gap between the halves means steps were lost. Pick the fastest straight one: travel moves will
        use it from now on, and pens shouldn't draw faster than it.</p>
      <table class="small">
        <thead><tr><th>line</th><th>speed</th><th>took</th><th></th></tr></thead>
        <tbody>
          {#each t.results as r, i (r.speed)}
            <tr>
              <td>{i + 1}</td>
              <td>{r.speed} mm/s</td>
              <td class={r.kept_up ? "muted" : "warn"}>{r.took_s} s{r.kept_up ? "" : ` (expected ${r.expect_s} s: it never really reached this speed)`}</td>
              <td><button class:primary={t.picked === r.speed} disabled={!live.connected} onclick={() => call("speedpick", { speed: r.speed }, `Travel speed set to ${r.speed} mm/s`)}>
                {t.picked === r.speed ? "Picked" : "Fastest straight"}</button></td>
            </tr>
            {#if r.time && !r.kept_up}
              <tr><td></td><td colspan="3" class="muted">stepping {r.time.move_s} s; standing still between pieces of a line
                {r.time.gap_s} s ({r.time.yield_s} s of it answering the network), longest stop {r.time.worst_gap_ms} ms{r.time.lost_s
                  ? `; held up mid-move ${r.time.lost_s} s`
                  : ""}</td></tr>
            {/if}
          {/each}
        </tbody>
      </table>
    {/if}
    <button disabled={!free || marking} onclick={speedTest}>{t?.results?.length ? "Run the speed test again" : "Run the speed test"}</button>
  {/if}
</section>

<style>
  table {
    border-collapse: collapse;
    margin: 6px 0;
  }
  th {
    text-align: left;
    font-weight: 600;
    color: var(--muted);
    padding: 2px 6px 2px 0;
  }
  td {
    padding: 2px 6px 2px 0;
  }
  td input {
    width: 72px;
  }
</style>
