<script>
  // The jobs. Each is a draft until you print it (Print… places the paper, then Print starts it);
  // nothing starts by itself. Archived jobs are tucked away at the bottom.
  import { live, ui, act, setPreview, showJob, fmtTime } from "./live.svelte.js";
  import { api } from "./api.js";

  let { selectId = null, onEdit } = $props();
  let jobs = $state([]);
  let detail = $state(null); // selected job (with problems)
  let editName = $state("");
  let dirty = $state(false); // offset dragged but not saved

  async function load() {
    jobs = (await act(() => api.get("/api/jobs"))) || [];
    if (ui.jobId) {
      const j = jobs.find((j) => j.id === ui.jobId);
      if (!j) select(null);
      else if (!dirty) detail = { ...detail, ...j };
    }
  }
  $effect(() => {
    void live.jobsRev;
    load();
  });
  $effect(() => {
    if (selectId) select(selectId);
    else if (ui.jobId) select(ui.jobId); // e.g. the printing job the board is already following
  });

  async function select(id) {
    ui.jobId = id;
    dirty = false;
    if (!id) {
      detail = null;
      setPreview(null);
      return;
    }
    const d = await showJob(id);
    if (!d) return;
    detail = d;
    editName = d.name;
  }

  const editable = $derived(detail && !["printing", "paused"].includes(detail.state));
  const canEdit = (j) => !["printing", "paused"].includes(j.state);

  const active = $derived(jobs.filter((j) => ["printing", "paused"].includes(j.state)));
  const shelved = $derived(jobs.filter((j) => !["printing", "paused"].includes(j.state)));
  // the hub lists them last changed first
  const drafts = $derived(shelved.filter((j) => j.state === "draft" && !j.archived));
  const history = $derived(
    shelved.filter((j) => j.state !== "draft" && !j.archived)
      .sort((a, b) => (b.progress.finished || b.updated || 0) - (a.progress.finished || a.updated || 0)),
  );
  const archived = $derived(shelved.filter((j) => j.archived));
  let showArchived = $state(false);
  const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
  // ---- a test part: a box drawn on the board over the job; the part is cut from its program as it stands
  let partFor = $state(null); // the job a box is being drawn for
  function startPart() {
    partFor = detail.id;
    ui.areaPick = { for: "part", active: true };
  }
  function endPart() {
    partFor = null;
    ui.areaPick = null;
  }
  $effect(() => {
    if (partFor && detail?.id !== partFor) endPart(); // another job was picked
  });
  $effect(() => () => ui.areaPick?.for === "part" && (ui.areaPick = null));
  const partRect = $derived(partFor && ui.areaPick?.for === "part" ? ui.areaPick.rect : null);
  async function makePart() {
    const n = await post(partFor, "part", { rect: $state.snapshot(partRect) }, "Test part saved as a draft");
    if (n) {
      endPart();
      select(n.id);
    }
  }
  async function reprint(j) {
    const n = await post(j.id, "reprint", {}, "A fresh copy, ready to print");
    if (n) select(n.id);
  }

  const post = (id, a, body, ok) => act(() => api.post(`/api/jobs/${id}/${a}`, body), ok);
  async function rename() {
    if (editName && editName !== detail.name) await act(() => api.patch(`/api/jobs/${detail.id}`, { name: editName }));
  }
  async function remove(j) {
    if (!confirm(`Delete “${j.name}” for good?\n\nIts drawing and history go too. (Archive keeps it, out of the way.)`)) return;
    await act(() => api.del(`/api/jobs/${j.id}`), "Deleted");
  }
  const archive = (j) => post(j.id, "archive", {}, "Archived");
  const unarchive = (j) => post(j.id, "unarchive", {}, "Back from the archive");
  // which pen has to be in the plotter to start (or resume) at a line, for multi-pen jobs
  async function penNote(j, line) {
    if (!(j.pens?.length > 1)) return "";
    const pv = await api.get(`/api/jobs/${j.id}/preview`).catch(() => null);
    if (!pv?.changes?.length) return "";
    let n = pv.changes[0][1];
    for (const [at, pen] of pv.changes) if (at < line) n = pen;
    const pen = pv.pens[n] ?? {};
    const kind = live.penTypes?.[pen.type]?.label;
    const what = [pen.name, kind, pen.width ? `${pen.width} mm` : ""].filter(Boolean).join(", ");
    return `\n\nPut in pen ${n + 1}${what ? ` (${what})` : ""} first. It will ask for the others as it goes (${pv.pens.length} pens).`;
  }

  // ---- printing a draft: its paper's place on the board is settled here first
  const printable = (j) => j?.state === "draft";
  const isHead = $derived(printable(detail));
  let firstPen = $state("");
  $effect(() => {
    const d = detail;
    firstPen = "";
    if (printable(d)) penNote(d, 0).then((t) => (firstPen = t.trim()));
  });
  let placeTimer;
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
      if (!(await act(() => api.patch(`/api/jobs/${id}`, { paper })))) return;
      const d = await showJob(id);
      if (d && detail?.id === id) detail = d;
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
    if (!d) return;
    const fresh = await showJob(d.id);
    if (fresh && detail?.id === d.id) detail = fresh;
  }
  const canStart = $derived(live.connected && live.spool.phase === "idle" && !(detail?.problems?.length));
  async function start(j) {
    await post(j.id, "start", {}, "Printing");
    select(j.id);
  }
  // resume where it stopped, or from a line chosen in the detail panel (1-based for people)
  let resumeLine = $state("");
  async function resume(j, line = j.progress.lines_done + 1) {
    line = Math.min(Math.max(1, Math.round(+line) || 1), j.stats.lines);
    const note = await penNote(j, line - 1);
    if (!confirm(`Resume “${j.name}” from line ${line} of ${j.stats.lines}?\n\nThe pen lifts, travels to that point and carries on. Is the pen position right?${note}`)) return;
    await post(j.id, "resume", { from_line: line - 1 }, "Resumed");
    select(j.id);
  }

  const pct = (j) => Math.round((100 * (j.id === live.spool.job_id ? live.spool.lines_done : j.progress.lines_done)) / Math.max(1, j.stats.lines));
  const stateLabel = { draft: "draft", printing: "printing", paused: "paused", done: "done",
    stopped: "stopped", interrupted: "interrupted", failed: "failed" };
</script>

{#snippet item(j)}
  <li class:sel={ui.jobId === j.id}>
    <button class="pick" onclick={() => select(j.id)}>
      <img src="/api/jobs/{j.id}/thumb.png?{j.updated}" alt="" loading="lazy" />
      <span class="info">
        <span class="nm">{j.name}</span>
        <span class="muted small">
          <span class="badge {j.state}">{stateLabel[j.state]}</span>
          {fmtTime(j.stats.est_s)} · {j.stats.lines} lines
          {#if ["stopped", "interrupted", "failed"].includes(j.state)}· at line {j.progress.lines_done}{/if}
          {#if j.state === "done" && j.progress.finished}· printed {when(j.progress.finished)}{/if}
          {#if j.pens?.length > 1}· <span class="dots" title="{j.pens.length} pens">{#each j.pens as pen}<span style="background:{pen.color}"></span>{/each}</span>{/if}
          {#if j.printed}· sent from a device, on {j.paper.preset === "Custom" ? `${j.paper.w} × ${j.paper.h} mm` : j.paper.preset}{/if}
        </span>
        {#if ["printing", "paused"].includes(j.state)}<span class="bar"><span style="width:{pct(j)}%"></span></span>{/if}
      </span>
    </button>
    <span class="acts">
      {#if j.archived}
        <button title="back to {j.state === 'draft' ? 'drafts' : 'history'}" onclick={() => unarchive(j)}>Restore</button>
        <button class="danger" onclick={() => remove(j)}>Delete</button>
      {:else if j.state === "printing" && live.spool.phase === "pen_change"}
        <button class="primary" onclick={() => act(() => api.post("/api/plotter/pen-changed"), "Carrying on")}>Pen changed</button>
        <button class="danger" onclick={() => act(() => api.post("/api/plotter/stop"))}>Stop</button>
      {:else if j.state === "printing"}
        <button onclick={() => act(() => api.post("/api/plotter/pause"))}>Pause</button>
        <button class="danger" onclick={() => act(() => api.post("/api/plotter/stop"))}>Stop</button>
      {:else if j.state === "paused"}
        <button class="primary" onclick={() => act(() => api.post("/api/plotter/resume"))}>Resume</button>
        <button class="danger" onclick={() => act(() => api.post("/api/plotter/stop"))}>Stop</button>
      {:else if j.state === "draft"}
        <button class="primary" title="place the paper and print" onclick={() => select(j.id)}>Print…</button>
        <button title="edit the drawing, paper or placement" onclick={() => onEdit?.(j)}>Edit</button>
        <button title="archive: out of the way, not deleted" aria-label="archive" onclick={() => archive(j)}>Archive</button>
      {:else}
        {#if ["stopped", "interrupted", "failed"].includes(j.state)}
          <button disabled={!live.connected || live.spool.phase !== "idle"} onclick={() => resume(j)}>Resume…</button>
        {/if}
        <button title="a fresh draft copy, ready to print; this record stays" onclick={() => reprint(j)}>Reprint</button>
        <button title="archive: out of the way, not deleted" aria-label="archive" onclick={() => archive(j)}>Archive</button>
      {/if}
    </span>
  </li>
{/snippet}

{#if active.length}
  <h3>Printing</h3>
  <ul>{#each active as j (j.id)}{@render item(j)}{/each}</ul>
{/if}

{#if detail}
  <section class="detail">
    <input class="jobname" bind:value={editName} disabled={!editable} onchange={rename} />
    <div class="row wrap">
      {#if editable}<button class="primary" onclick={() => onEdit?.(detail)}>Edit</button>{/if}
      <a class="btn" href="/api/jobs/{detail.id}/gcode" download>G-code</a>
      <button onclick={() => post(detail.id, "duplicate", {}, "Duplicated")}>Duplicate</button>
      <button title="print just part of it, exactly as the whole would draw it there, on a small bit of paper" disabled={!!partFor} onclick={startPart}>Test a part</button>
      {#if editable}
        {#if detail.archived}<button onclick={() => unarchive(detail)}>Restore</button>
        {:else}<button onclick={() => archive(detail)}>Archive</button>{/if}
        <button class="danger" onclick={() => remove(detail)}>Delete</button>
      {/if}
    </div>
    {#if partFor}
      <div class="partbox">
        {#if partRect}
          <p class="small">Test part: <strong>{partRect.w} × {partRect.h} mm</strong>, cut from the job exactly as it is
            (same lines, pens and speeds), on paper that size where that part of the whole would go.</p>
          <div class="row wrap">
            <button class="primary" onclick={makePart}>Make the test</button>
            <button onclick={() => (ui.areaPick = { for: "part", active: true })}>Draw again</button>
            <button onclick={endPart}>Cancel</button>
          </div>
        {:else}
          <div class="row wrap">
            <span class="small">Drag a box on the board over the part to test.</span>
            <button onclick={endPart}>Cancel</button>
          </div>
        {/if}
      </div>
    {/if}
    {#if isHead}
      <div class="startbox">
        <h3>Print</h3>
        <p class="small">
          <strong>{detail.paper.preset === "Custom" ? `${detail.paper.w} × ${detail.paper.h} mm` : detail.paper.preset}</strong>
        </p>
        <div class="grid2">
          <label for="sx">Top-left on board</label>
          <div class="row">
            <input id="sx" type="number" step="0.5" value={detail.paper.x} onchange={(e) => placePaper(e.target.value, detail.paper.y)} />
            <input type="number" step="0.5" value={detail.paper.y} onchange={(e) => placePaper(detail.paper.x, e.target.value)} />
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
        <div class="row">
          <button class="primary" disabled={!canStart} onclick={() => start(detail)}>Print</button>
          {#if !live.connected}<span class="muted small">the plotter isn't connected</span>
          {:else if live.spool.phase !== "idle"}<span class="muted small">another job is running</span>{/if}
        </div>
      </div>
    {:else}
      <p class="muted small">
        Paper: {detail.paper.preset === "Custom" ? `${detail.paper.w} × ${detail.paper.h} mm` : detail.paper.preset}
        {#if detail.paper.thickness > 0}({detail.paper.thickness} mm thick){/if}
        at board ({detail.paper.x}, {detail.paper.y}) · drawing offset ({detail.offset.x}, {detail.offset.y})
      </p>
    {/if}
    {#if ["stopped", "interrupted", "failed"].includes(detail.state)}
      <div class="row">
        <span class="small">Resume from line</span>
        <input type="number" min="1" max={detail.stats.lines} placeholder={String(detail.progress.lines_done + 1)} bind:value={resumeLine} />
        <button disabled={!live.connected || live.spool.phase !== "idle"} onclick={() => resume(detail, resumeLine || detail.progress.lines_done + 1)}>Resume</button>
      </div>
    {/if}
    {#if !isHead}{#each detail.problems || [] as pr}<p class="warn small">{pr}</p>{/each}{/if}
    {#each detail.warnings || [] as w}<p class="muted small">⚠ {w}</p>{/each}
    {#if detail.log?.length}
      <details><summary class="small">History</summary>
        <pre class="log">{detail.log.map(([t, s]) => `${new Date(t * 1000).toLocaleString()}  ${s}`).join("\n")}</pre>
      </details>
    {/if}
  </section>
{/if}

<h3>Drafts</h3>
{#if drafts.length}
  <ul>{#each drafts as j (j.id)}{@render item(j)}{/each}</ul>
{:else}
  <p class="muted small">No drafts.</p>
{/if}

<h3>History</h3>
{#if history.length}
  <ul>{#each history as j (j.id)}{@render item(j)}{/each}</ul>
{:else}
  <p class="muted small">Nothing printed yet.</p>
{/if}

{#if archived.length}
  <button class="archtoggle small" aria-expanded={showArchived} onclick={() => (showArchived = !showArchived)}>
    {showArchived ? "▾" : "▸"} Archived ({archived.length})
  </button>
  {#if showArchived}<ul class="arch">{#each archived as j (j.id)}{@render item(j)}{/each}</ul>{/if}
{/if}

<style>
  .startbox {
    border: 1px solid var(--accent);
    background: var(--accent-soft);
    border-radius: 6px;
    padding: 4px 10px 8px;
    margin: 6px 0;
  }
  .startbox h3 {
    margin-top: 6px;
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
  .dots {
    display: inline-flex;
    gap: 2px;
    vertical-align: -1px;
  }
  .dots span {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    border: 1px solid rgba(0, 0, 0, 0.2);
  }
  ul {
    list-style: none;
    margin: 0 0 8px;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  li {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    border: 1px solid var(--line);
    border-radius: 6px;
    background: var(--panel);
    padding: 4px;
  }
  li.sel {
    border-color: var(--accent);
    box-shadow: 0 0 0 1px var(--accent);
  }
  .pick {
    display: flex;
    gap: 8px;
    align-items: center;
    flex: 1;
    min-width: 0;
    border: 0;
    background: none;
    text-align: left;
    padding: 2px;
  }
  .pick img {
    width: 44px;
    height: 44px;
    object-fit: contain;
    background: white;
    border: 1px solid var(--line);
    border-radius: 4px;
    flex: none;
  }
  .info {
    display: flex;
    flex-direction: column;
    min-width: 0;
    gap: 2px;
    flex: 1;
  }
  .nm {
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .acts {
    display: flex;
    gap: 3px;
    flex: none;
  }
  .acts button {
    padding: 4px 8px;
  }
  .bar {
    height: 4px;
    background: var(--line);
    border-radius: 2px;
    overflow: hidden;
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--accent);
  }
  .badge {
    border-radius: 3px;
    padding: 0 4px;
    background: var(--line);
    color: var(--text);
  }
  .badge.printing {
    background: var(--accent);
    color: white;
  }
  .badge.done {
    background: #d5f0dc;
    color: #1d6b38;
  }
  .badge.stopped,
  .badge.interrupted,
  .badge.failed {
    background: #fbe2d0;
    color: #9a4a10;
  }
  .detail {
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 8px;
    margin: 8px 0;
    background: var(--panel);
  }
  input[type="number"] {
    width: 72px;
  }
  .jobname {
    width: 100%;
    box-sizing: border-box;
    font-weight: 600;
    margin-bottom: 6px;
  }
  .archtoggle {
    border: 0;
    background: none;
    padding: 6px 0;
    color: var(--muted);
    font-weight: 600;
  }
  .arch li {
    opacity: 0.75;
  }
  .partbox {
    border: 1px dashed #f67400;
    border-radius: 6px;
    padding: 6px 8px;
    margin: 6px 0;
  }
</style>
