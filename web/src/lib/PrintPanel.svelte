<script>
  // Printing a saved job: where its paper goes on the board, what kind of paper it is, the checks, and
  // the Print button. Used by the editor's last step and by a selected job in the list. A job that's
  // already been printed (or stopped) can't be printed again as it is: it offers a fresh copy, or to
  // carry on where it stopped.
  //
  // `action` (bindable) is the one big thing to do here ({label, disabled, note, run}), so the editor
  // can put it in its footer; with `button` the panel shows it itself.
  import { live, ui, act, showJob, penNote, resumeJob } from "./live.svelte.js";
  import { api } from "./api.js";

  let { jobId, button = true, onJob, onStarted, action = $bindable(null) } = $props();
  let detail = $state(null);

  async function load(id) {
    const d = await showJob(id);
    if (d && id === jobId) detail = d;
  }
  $effect(() => {
    const id = jobId;
    void live.jobsRev;
    if (id && !placeTimer) load(id);
  });

  const printable = $derived(detail?.state === "draft");
  let firstPen = $state("");
  $effect(() => {
    const d = detail;
    firstPen = "";
    if (d?.state === "draft") penNote(d, 0).then((t) => (firstPen = t.trim()));
  });

  let placeTimer = null;
  // move the paper: the board shows it at once; the job is saved (and re-checked) a moment later
  function placePaper(x, y, thickness = detail?.paper.thickness ?? 0) {
    if (!detail) return;
    const paper = { ...detail.paper, x: Math.round(+x * 10) / 10, y: Math.round(+y * 10) / 10,
      thickness: Math.max(0, Math.round((+thickness || 0) * 10) / 10) };
    detail = { ...detail, paper };
    ui.paper = { ...paper };
    clearTimeout(placeTimer);
    placeTimer = setTimeout(async () => {
      const id = detail.id;
      const ok = await act(() => api.patch(`/api/jobs/${id}`, { paper }));
      placeTimer = null;
      if (ok) await load(id);
    }, 400);
  }
  function cornerFromPen() {
    const pen = live.plotter?.pen;
    if (pen) placePaper(pen[0], pen[1]);
  }
  // the paper type it'll be printed on: the drawing is made again for it
  let mediaBusy = $state(false);
  async function setMedia(m) {
    mediaBusy = true;
    const d = await act(() => api.post(`/api/jobs/${detail.id}/media`, { media: m }));
    mediaBusy = false;
    if (d) await load(d.id);
  }

  const busyElsewhere = $derived(live.spool.phase !== "idle");
  async function start() {
    const j = detail;
    if (!(await act(() => api.post(`/api/jobs/${j.id}/start`, {}), "Printing"))) return;
    onStarted?.(j);
  }
  async function reprint() {
    const n = await act(() => api.post(`/api/jobs/${detail.id}/reprint`, {}), "A fresh copy, ready to print");
    if (n) onJob?.(n);
  }
  async function resume() {
    if (await resumeJob(detail)) onStarted?.(detail);
  }

  const paperName = (pp) => (pp.preset === "Custom" ? `${pp.w} × ${pp.h} mm` : pp.preset);
  const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
  const resumable = $derived(["stopped", "interrupted", "failed"].includes(detail?.state));

  $effect(() => {
    const d = detail;
    if (!d) action = { label: "Print", disabled: true, note: "", run: null };
    else if (printable)
      action = {
        label: "Print",
        disabled: !live.connected || busyElsewhere || !!d.problems?.length || mediaBusy,
        note: !live.connected ? "the plotter isn't connected" : busyElsewhere ? "another job is running" : d.problems?.length ? "it won't fit where it is" : "",
        run: start,
      };
    else if (resumable)
      action = { label: `Resume from line ${d.progress.lines_done + 1}`, disabled: !live.connected || busyElsewhere, note: "", run: resume };
    else if (["printing", "paused"].includes(d.state)) action = { label: "Print", disabled: true, note: "it's printing now", run: null };
    else action = { label: "Reprint", disabled: false, note: "", run: reprint };
  });
</script>

{#if detail}
  {#if printable}
    <div class="startbox">
      <p class="small"><strong>{paperName(detail.paper)}</strong></p>
      <div class="grid2">
        <label for="sx">Top-left on board</label>
        <div class="row">
          <input id="sx" type="number" step="0.5" value={detail.paper.x} onchange={(e) => placePaper(e.target.value, detail.paper.y)} />
          <input type="number" step="0.5" aria-label="top of the paper on the board" value={detail.paper.y} onchange={(e) => placePaper(detail.paper.x, e.target.value)} />
        </div>
        <label for="smed" title="how ink behaves on it: the drawing is made again for it">Paper type</label>
        <select id="smed" disabled={mediaBusy} value={detail.paper.media || "printer"} onchange={(e) => setMedia(e.target.value)}>
          {#each Object.entries(live.media ?? {}) as [k, m]}<option value={k}>{m.label}</option>{/each}
        </select>
        <label for="sth" title="how far the drawing surface stands off the board: 0 for paper, the depth of a box canvas">Thickness (mm)</label>
        <div class="row">
          <input id="sth" type="number" step="1" min="0" value={detail.paper.thickness ?? 0}
            onchange={(e) => placePaper(detail.paper.x, detail.paper.y, e.target.value)} />
          <span class="muted small">{detail.paper.thickness > 0 ? "the belts are adjusted for it" : "paper, flat on the board"}</span>
        </div>
      </div>
      <div class="row">
        <button disabled={!live.plotter?.pen} onclick={cornerFromPen}>Corner = pen position</button>
        <span class="muted small">jog the pen onto the paper's top-left corner first</span>
      </div>
      {#if mediaBusy}<p class="muted small">Making the drawing again for that paper…</p>{/if}
      {#each detail.problems || [] as pr}<p class="warn small">Can't print: {pr}.</p>{/each}
      {#each detail.cautions || [] as c}<p class="caution small">⚠ {c}</p>{/each}
      <ol class="small checks">
        <li>The paper is stuck down where the board shows it.</li>
        <li>The green marker on the board is where the real pen is.</li>
        {#if firstPen}<li>{firstPen}</li>{/if}
      </ol>
      {#if button && action}
        <div class="row">
          <button class="primary" disabled={action.disabled} onclick={() => action.run?.()}>{action.label}</button>
          {#if action.note}<span class="muted small">{action.note}</span>{/if}
        </div>
      {/if}
    </div>
  {:else}
    <div class="donebox">
      {#if detail.state === "done"}
        <p class="small">Printed{detail.progress.finished ? ` on ${when(detail.progress.finished)}` : ""}, on {paperName(detail.paper)}.
          It stays in the history as it is: <strong>Reprint</strong> makes a fresh copy to print. Changing it in the earlier
          steps and saving turns it back into a draft.</p>
      {:else if resumable}
        <p class="small">Stopped at line {detail.progress.lines_done} of {detail.stats.lines}. Carry on from there, or make a
          fresh copy to print from the top.</p>
        <button onclick={reprint}>Reprint from the top</button>
      {:else}
        <p class="small">It's printing now.</p>
      {/if}
      {#if button && action && !["printing", "paused"].includes(detail.state)}
        <div class="row">
          <button class="primary" disabled={action.disabled} onclick={() => action.run?.()}>{action.label}</button>
          {#if action.note}<span class="muted small">{action.note}</span>{/if}
        </div>
      {/if}
    </div>
  {/if}
{:else}
  <p class="muted small">Loading…</p>
{/if}

<style>
  .startbox,
  .donebox {
    border: 1px solid var(--accent);
    background: var(--accent-soft);
    border-radius: 6px;
    padding: 4px 10px 8px;
    margin: 6px 0;
  }
  .donebox {
    border-color: var(--line);
    background: var(--panel);
  }
  .startbox .grid2 input {
    width: 84px;
  }
  .startbox .grid2 > select {
    max-width: none;
  }
  .caution {
    color: var(--warn);
    background: #fff4e5;
    border-radius: 4px;
    padding: 3px 6px;
    margin: 4px 0;
  }
  .checks {
    margin: 6px 0;
    padding-left: 18px;
  }
  .checks li {
    display: list-item;
    border: none;
    background: none;
    padding: 1px 0;
    margin: 0;
  }
</style>
