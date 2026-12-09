<script>
  // The jobs. Each is a draft until you print it (Print… places the paper, then Print starts it);
  // nothing starts by itself. Archived jobs are tucked away at the bottom.
  import { live, ui, act, setPreview, showJob, fmtTime, resumeJob } from "./live.svelte.js";
  import { api } from "./api.js";
  import { listAutosaves, dropAutosave } from "./autosave.js";
  import PrintPanel from "./PrintPanel.svelte";

  let { selectId = null, onEdit, onResume } = $props();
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
  // ---- printing a draft (PrintPanel: where the paper goes on the board, then Print)
  const printable = (j) => j?.state === "draft";
  const isHead = $derived(printable(detail));
  // resume where it stopped, or from a line chosen in the detail panel (1-based for people)
  let resumeLine = $state("");
  async function resume(j, line) {
    if (await resumeJob(j, line)) select(j.id);
  }
  // the editor's steps open on jobs made from a picture or G-code; a blank-page drawing has its own editor
  const wizard = (j) => j.source?.type !== "drawing";
  function printIt(j) {
    if (wizard(j)) onEdit?.(j, "print");
    else select(j.id);
  }

  // ---- unsaved work (autosaves): new jobs never saved, and changes to saved ones
  let autosaves = $state([]);
  $effect(() => {
    void live.autosavesRev;
    void live.jobsRev;
    listAutosaves().then((a) => (autosaves = a));
  });
  const unsavedFor = $derived(Object.fromEntries(autosaves.filter((a) => a.job_id).map((a) => [a.job_id, a])));
  const ago = (t) => {
    const s = Math.max(0, Date.now() / 1000 - t);
    return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 * 1.5 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
  };
  async function discard(a) {
    const what = a.job_id ? `your unsaved changes to “${a.name || "this job"}”? The saved job stays as it was.` : `the unsaved job “${a.name || "untitled"}”?`;
    if (!confirm(`Throw away ${what}`)) return;
    await dropAutosave(a.key);
    autosaves = autosaves.filter((x) => x.key !== a.key);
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
          {#if unsavedFor[j.id]}· <span class="badge unsaved" title="changed {ago(unsavedFor[j.id].saved)}, not saved yet">unsaved changes</span>{/if}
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
        <button class="primary" title="place the paper and print (or change it first)" onclick={() => printIt(j)}>Print…</button>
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

{#if autosaves.length}
  <h3>Not saved yet</h3>
  <ul class="unsaved">
    {#each autosaves as a (a.key)}
      <li>
        <button class="pick" onclick={() => onResume?.(a.key)}>
          {#if a.image_id}<img src="/api/images/{a.image_id}" alt="" loading="lazy" />{:else if a.job_id}<img src="/api/jobs/{a.job_id}/thumb.png" alt="" loading="lazy" />{/if}
          <span class="info">
            <span class="nm">{a.job_id ? `Changes to ${a.name || "a job"}` : a.name || "Untitled"}</span>
            <span class="muted small">{a.job_id ? "not saved into the job yet" : "a new job, never saved"} · {ago(a.saved)}</span>
          </span>
        </button>
        <span class="acts">
          <button class="primary" onclick={() => onResume?.(a.key)}>Carry on</button>
          <button onclick={() => discard(a)}>Discard</button>
        </span>
      </li>
    {/each}
  </ul>
  <p class="muted small">Unsaved work is kept for a week.</p>
{/if}

{#if active.length}
  <h3>Printing</h3>
  <ul>{#each active as j (j.id)}{@render item(j)}{/each}</ul>
{/if}

{#if detail}
  <section class="detail">
    <input class="jobname" bind:value={editName} disabled={!editable} onchange={rename} />
    <div class="row wrap">
      {#if editable}<button class="primary" onclick={() => onEdit?.(detail, wizard(detail) ? "print" : null)}>Edit</button>{/if}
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
      <h3>Print</h3>
      <PrintPanel jobId={detail.id} onStarted={(j) => select(j.id)} onJob={(n) => select(n.id)} />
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
  .badge.unsaved {
    background: #fdf0d5;
    color: #8a5a00;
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
