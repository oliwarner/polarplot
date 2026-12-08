<script>
  // The job that's printing now: progress and the three controls that matter. Deliberately no jogging.
  import { live, ui, act, fmtTime, progressTime } from "./live.svelte.js";
  import { api } from "./api.js";

  let job = $state(null); // last job shown here (kept after it finishes, until you leave the tab)
  let now = $state(Date.now() / 1000);
  $effect(() => {
    const id = setInterval(() => (now = Date.now() / 1000), 1000);
    return () => clearInterval(id);
  });

  const sp = $derived(live.spool);
  const active = $derived(sp.phase !== "idle");
  $effect(() => {
    void live.jobsRev;
    const id = sp.job_id || job?.id;
    if (id) api.get(`/api/jobs/${id}`).then((j) => (job = j)).catch(() => {});
  });

  const lines = $derived(job?.stats.lines ?? 0);
  const done = $derived(active && sp.job_id === job?.id ? sp.lines_done : job?.progress.lines_done ?? 0);
  const pct = $derived(lines ? (100 * done) / lines : 0);
  const pv = $derived(ui.jobId === job?.id ? ui.preview : null);
  // time: how far through the plan we are, scaled by how fast it's actually going
  // (a resumed job's clock starts at the resume, so its pace counts from the line it resumed at)
  const from = $derived(job?.progress.from_line ?? 0);
  const planned = $derived(pv ? pv.total : job?.stats.est_s ?? 0);
  const plannedAt = (n) => (pv ? progressTime(pv, n) : lines ? (planned * n) / lines : 0);
  const plannedDone = $derived(plannedAt(done));
  const started = $derived(job?.progress.started);
  // time spent waiting for pen changes doesn't count against the plotter's pace
  const waiting = $derived(active && sp.job_id === job?.id && sp.pen_wait ? now - sp.pen_wait.since : 0);
  const waited = $derived((job?.progress.waited ?? 0) + waiting);
  const elapsed = $derived(started ? Math.max(0, (job.progress.finished || now) - started - waited) : 0);
  const pens = $derived(pv?.pens ?? job?.pens ?? []);
  const penNow = $derived(active && sp.job_id === job?.id ? sp.pen ?? 0 : -1);
  const penWait = $derived(active && sp.job_id === job?.id ? sp.pen_wait : null);
  const sinceStart = $derived(plannedDone - plannedAt(from));
  const pace = $derived(sinceStart > 5 && elapsed > 5 ? elapsed / sinceStart : 1);
  const remaining = $derived(Math.max(0, (planned - plannedDone) * pace));
  const eta = $derived(active ? new Date((now + remaining) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");

  function stop() {
    if (confirm(`Stop “${job.name}”?\n\nThe pen lifts and the job can be resumed later from where it stopped.`))
      act(() => api.post("/api/plotter/stop"), "Stopped");
  }
</script>

{#if job}
  <section class="card">
    <div class="head">
      <img src="/api/jobs/{job.id}/thumb.png?{job.updated}" alt="" />
      <div class="grow">
        <div class="nm">{job.name}</div>
        <div class="muted small">
          {#if sp.phase === "paused"}Paused{:else if sp.phase === "pen_change"}Waiting for a pen change{:else if active}Printing{:else}{job.state === "done" ? "Finished" : job.state[0].toUpperCase() + job.state.slice(1)}{/if}
          · {job.paper.preset === "Custom" ? `${job.paper.w} × ${job.paper.h} mm` : job.paper.preset}
        </div>
      </div>
    </div>

    <div class="big">{Math.floor(pct)}<span>%</span></div>
    <div class="bar"><span style="width:{pct}%"></span></div>

    <dl>
      <dt>Lines</dt><dd>{done.toLocaleString()} of {lines.toLocaleString()}</dd>
      <dt>Drawing for</dt><dd>{fmtTime(elapsed)}{waited > 1 ? ` (and ${fmtTime(waited)} on pen changes)` : ""}</dd>
      {#if active}
        <dt>Remaining</dt><dd>≈ {fmtTime(remaining)}{pace !== 1 ? ` (running at ${Math.round(100 / pace)}% of the estimate)` : ""}</dd>
        <dt>Finishes</dt><dd>about {eta}</dd>
      {:else if job.progress.finished}
        <dt>Ended</dt><dd>{new Date(job.progress.finished * 1000).toLocaleString()}</dd>
      {/if}
      {#if started}<dt>Started</dt><dd>{new Date(started * 1000).toLocaleString()}</dd>{/if}
    </dl>

    {#if pens.length > 1}
      <ol class="penlist">
        {#each pens as pen, i}
          <li class:now={i === penNow && !penWait} class:want={penWait?.pen === i}>
            <span class="sw" style="background:{pen.color}"></span>
            <span>{pen.name || `Pen ${i + 1}`} · {pen.width} mm</span>
            {#if penWait?.pen === i}<strong>put this one in</strong>{:else if i === penNow}<span class="muted">drawing</span>{/if}
          </li>
        {/each}
      </ol>
    {/if}

    {#if active}
      <div class="row ctl">
        {#if sp.phase === "pen_change"}
          <button class="primary" onclick={() => act(() => api.post("/api/plotter/pen-changed"), "Carrying on")}>Pen changed</button>
        {:else if sp.phase === "paused"}
          <button class="primary" onclick={() => act(() => api.post("/api/plotter/resume"))}>Resume</button>
        {:else}
          <button onclick={() => act(() => api.post("/api/plotter/pause"))}>Pause</button>
        {/if}
        <button class="danger" onclick={stop}>Stop…</button>
      </div>
      <p class="muted small">Jogging and manual moves are locked while a job is printing.</p>
    {:else}
      <p class="muted small">This job has ended. It's in the Queue tab's History.</p>
    {/if}
  </section>
{:else}
  <p class="muted">Nothing is printing.</p>
{/if}

<style>
  .card {
    margin-top: 10px;
  }
  .head {
    display: flex;
    gap: 10px;
    align-items: center;
  }
  .head img {
    width: 64px;
    height: 64px;
    object-fit: contain;
    background: white;
    border: 1px solid var(--line);
    border-radius: 6px;
  }
  .nm {
    font-weight: 700;
    font-size: 16px;
  }
  .big {
    font-size: 44px;
    font-weight: 700;
    margin: 14px 0 4px;
    font-variant-numeric: tabular-nums;
  }
  .big span {
    font-size: 22px;
    color: var(--muted);
    margin-left: 2px;
  }
  .bar {
    height: 10px;
    background: var(--line);
    border-radius: 5px;
    overflow: hidden;
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--accent);
    transition: width 0.4s;
  }
  dl {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 4px 14px;
    margin: 14px 0;
  }
  dt {
    color: var(--muted);
  }
  dd {
    margin: 0;
    font-variant-numeric: tabular-nums;
  }
  .penlist {
    list-style: none;
    padding: 0;
    margin: 0 0 12px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .penlist li {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 3px 6px;
    border-radius: 5px;
  }
  .penlist li.now {
    background: var(--accent-soft);
  }
  .penlist li.want {
    background: #e3f2fb;
    outline: 2px solid #3daee9;
  }
  .penlist .sw {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    border: 1px solid rgba(0, 0, 0, 0.2);
  }
  .ctl button {
    padding: 8px 18px;
  }
</style>
