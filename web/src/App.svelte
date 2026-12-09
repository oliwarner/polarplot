<script>
  import { untrack } from "svelte";
  import { live, ui, act, setPreview, showJob, progressTime, fmtTime } from "./lib/live.svelte.js";
  import { api } from "./lib/api.js";
  import Board from "./lib/Board.svelte";
  import Scrubber from "./lib/Scrubber.svelte";
  import Controls from "./lib/Controls.svelte";
  import Recover from "./lib/Recover.svelte";
  import NewJob from "./lib/NewJob.svelte";
  import Draw from "./lib/Draw.svelte";
  import Queue from "./lib/Queue.svelte";
  import Settings from "./lib/Settings.svelte";
  import Job from "./lib/Job.svelte";
  import { rememberedEditor, getAutosave } from "./lib/autosave.js";

  let selectId = $state(null);
  let editJob = $state(null); // a job open in the editor
  let startStep = $state(null); // the editor's step to open on (a saved job: Print)
  let resumeKey = $state(null); // unsaved work (an autosave) to carry on with in the editor
  let composing = $state(false); // the editor (top of Queue) has a picture or job in it: the list hides
  let formKey = $state(0); // bumped to give the editor a fresh start
  let drawing = $state(null); // a blank-page drawing open in the editor: {paper, job}

  // phones: the board is a tab of its own (the whole screen), not squeezed above the panel
  let narrow = $state(typeof matchMedia !== "undefined" && matchMedia("(max-width: 800px)").matches);
  $effect(() => {
    const mq = matchMedia("(max-width: 800px)");
    const on = () => (narrow = mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  });
  let boardTab = $state(false);
  let headerH = $state(49);
  // things done on the board bring it up, and go back to the panel when they're done
  let autoBoard = false;
  $effect(() => {
    const want = !!ui.areaPick?.active || !!ui.draw;
    untrack(() => {
      if (!narrow) return;
      if (want && !boardTab) ((boardTab = true), (autoBoard = true));
      else if (!want && autoBoard) ((boardTab = false), (autoBoard = false));
    });
  });
  const printing = $derived(live.spool.phase !== "idle");
  // "Current job" only exists while something prints (and stays while you're looking at it)
  // "Recover" only exists while the pen position is lost or in doubt (after a restart or a power cut)
  const lost = $derived(live.connected && !!live.plotter && (!live.plotter.pen || !live.penOk));
  const tabs = $derived([
    ...(lost || ui.tab === "recover" ? [["recover", "Recover"]] : []),
    ...(printing || ui.tab === "job" ? [["job", "Current job"]] : []),
    ["queue", "Jobs"], ["control", "Control"], ["settings", "Settings"],
  ]);
  // When a print starts (or you open the page during one), go to Current job: no jog buttons to knock.
  // Not if you're editing a job or changing settings.
  let wasPrinting = false;
  $effect(() => {
    const p = printing;
    if (p && !wasPrinting && untrack(() => ui.tab !== "settings" && !composing)) {
      untrack(() => go("job"));
    }
    wasPrinting = p;
  });

  // Position lost: open Recover (not if you're editing a job or changing settings). Found again: on to
  // Control, to check it with a jog.
  let wasLost = false;
  $effect(() => {
    const l = lost;
    if (l && !wasLost && untrack(() => ui.tab !== "settings" && !composing)) untrack(() => go("recover"));
    if (!l && wasLost && untrack(() => ui.tab === "recover")) untrack(() => go("control"));
    wasLost = l;
  });

  function go(tab) {
    boardTab = false;
    autoBoard = false;
    if (tab === ui.tab) return;
    if (tab === "control") setPreview(null, "", undefined, null);
    if (tab !== "queue") ui.jobId = null;
    selectId = null;
    ui.tab = tab;
  }
  function saved(job) {
    closed(job);
  }
  // the editor (or a blank-page drawing) was closed: back to the list, with its job picked
  function closed(job = null) {
    editJob = null;
    startStep = null;
    resumeKey = null;
    drawing = null;
    composing = false;
    formKey++;
    selectId = job?.id ?? null;
    ui.tab = "queue";
  }
  const cancelled = () => closed();
  // printing started from the editor: watch it
  function printed() {
    closed();
    go("job");
  }
  function edit(job, step = null) {
    if (job.source?.type === "drawing") {
      drawing = { job, paper: job.paper };
      composing = true;
      formKey++;
      ui.tab = "queue";
      return;
    }
    editJob = job;
    startStep = step;
    resumeKey = null;
    formKey++;
    ui.tab = "queue";
  }
  function resume(key) {
    editJob = null;
    startStep = null;
    resumeKey = key;
    drawing = null;
    formKey++;
    ui.tab = "queue";
  }
  // a refresh (or the phone reloading the page) opens the editor again where it was, with any unsaved work
  (async () => {
    const was = rememberedEditor();
    if (!was) return;
    if (was.key && (await getAutosave(was.key))) return resume(was.key);
    if (was.job_id) {
      const job = await api.get(`/api/jobs/${was.job_id}`).catch(() => null);
      if (job) edit(job, was.step);
    }
  })();

  // Whatever this client is doing, a job that's printing takes over the board (unless you're in the
  // middle of editing one): its drawing, paper, what's been drawn so far and the live pen.
  $effect(() => {
    const id = live.spool.phase !== "idle" ? live.spool.job_id : null;
    if (id && !composing && ui.jobId !== id) untrack(() => showJob(id));
  });
  let lastPrinting = null;
  $effect(() => {
    const s = live.spool;
    if (s.phase !== "idle" && s.job_id === ui.jobId && ui.preview) {
      const t = progressTime(ui.preview, s.lines_done);
      untrack(() => (ui.t = t));
      lastPrinting = s.job_id;
    } else if (s.phase === "idle" && lastPrinting && lastPrinting === untrack(() => ui.jobId)) {
      untrack(() => showJob(lastPrinting)); // finished (or stopped): show it as it ended
      lastPrinting = null;
    }
  });

  const sp = $derived(live.spool);
  const st = $derived(live.plotter);
  const following = $derived(sp.phase !== "idle" && sp.job_id === ui.jobId);
  // the pen a waiting job wants: its colour and a name for it
  let jobPens = $state([]);
  $effect(() => {
    const id = sp.phase === "pen_change" ? sp.job_id : null;
    if (id) api.get(`/api/jobs/${id}/preview`).then((pv) => (jobPens = pv.pens)).catch(() => {});
  });
  const penWanted = $derived.by(() => {
    const n = sp.pen_wait?.pen ?? 0;
    const pen = jobPens[n] ?? {};
    const bits = [pen.name, pen.width ? `${pen.width} mm` : ""].filter(Boolean).join(", ");
    return { color: pen.color ?? "#999", label: `pen ${n + 1}${bits ? ` (${bits})` : ""}` };
  });
  const penChanged = () => act(() => api.post("/api/plotter/pen-changed"), "Carrying on");
</script>

<header bind:clientHeight={headerH}>
  <div class="brand"><img src="/logo.svg" alt="" />Polar Plot</div>
  <div class="pill" class:ok={live.connected && st?.state !== "no_power"} title={st?.error || live.error}>
    <span class="dot"></span>{live.connected ? (st?.state === "no_power" ? "motor power off" : (st?.state ?? "connected")) : live.wsUp ? "plotter offline" : "hub offline"}
  </div>
  {#if sp.phase !== "idle"}
    <button class="job" onclick={() => ((selectId = sp.job_id), (ui.tab = "queue"))}>
      <span class="nm">{sp.name}</span>
      <span class="bar"><span style="width:{(100 * sp.lines_done) / Math.max(1, sp.lines)}%"></span></span>
      <span class="small">{sp.phase === "paused" ? "paused" : sp.phase === "pen_change" ? "pen change" : `${Math.round((100 * sp.lines_done) / Math.max(1, sp.lines))}%`}</span>
    </button>
    {#if sp.phase === "pen_change"}
      <button class="primary" onclick={penChanged}>Pen changed</button>
    {:else if sp.phase === "paused"}
      <button class="primary" onclick={() => act(() => api.post("/api/plotter/resume"))}>Resume</button>
    {:else}
      <button onclick={() => act(() => api.post("/api/plotter/pause"))}>Pause</button>
    {/if}
  {/if}
  <button class="danger stopall" onclick={() => act(() => api.post("/api/plotter/stop"), "Stopped")}>Stop</button>
</header>

{#if sp.phase === "pen_change" && sp.pen_wait}
  {@const want = penWanted}
  <div class="banner pen">
    <span class="sw" style="background:{want.color}"></span>
    <span><strong>Pen change:</strong> put in <strong>{want.label}</strong>
      {sp.pen_wait.parked ? "(it's resting in the cradle)" : "(the pen is lifted where it stopped)"}, then</span>
    <button class="primary" onclick={penChanged}>Pen changed</button>
  </div>
{/if}

{#if live.connected && !live.penOk}
  <div class="banner">
    {#if live.penLost === "release"}<strong>The motors were released.</strong> The pen position may be wrong (the gondola can drop or slide).
    {:else}<strong>The plotter restarted.</strong> Its pen position may be wrong (a power cut drops the gondola).{/if}
    Find it again on the <button class="link" onclick={() => go("recover")}>Recover</button> tab, or
    <button onclick={() => act(() => api.post("/api/plotter/confirm-pen"), "Pen position confirmed")}>the position is right</button>
    {#if live.plotter?.cradle && (live.settings?.cradle?.enabled || live.plotter?.parked)}
      or sit it in the cradle with both belts just taut and
      <button onclick={() => act(() => api.post("/api/plotter/in-cradle"), "Pen position reset from the cradle")}>it's in the cradle</button>
    {/if}
  </div>
{/if}

<main class:boardtab={narrow && boardTab} style="--head:{headerH}px">
  <aside>
    <nav>
      {#if narrow}<button class:on={boardTab} onclick={() => ((boardTab = true), (autoBoard = false))}>Board</button>{/if}
      {#each tabs as [k, label]}
        <button class:on={ui.tab === k && !(narrow && boardTab)} onclick={() => go(k)}>{label}</button>
      {/each}
    </nav>
    <div class="panel" class:editing={ui.tab === "queue" && composing && !drawing}>
      {#if ui.tab === "recover"}<Recover />
      {:else if ui.tab === "job"}<Job />
      {:else if ui.tab === "control"}<Controls />
      {:else if ui.tab === "queue"}
        {#key formKey}
          {#if drawing}<Draw paper={drawing.paper} editJob={drawing.job} onSaved={saved} onCancel={cancelled} />
          {:else}<NewJob onClose={closed} onPrinted={printed} onOpen={edit} onActive={(v) => (composing = v)} {editJob} {startStep} {resumeKey}
              onBlank={(paper) => ((drawing = { paper }), (composing = true), formKey++)} />{/if}
        {/key}
        {#if !composing && !drawing}<Queue {selectId} onEdit={edit} onResume={resume} />{/if}
      {:else if live.settings}<Settings />{/if}
    </div>
  </aside>
  <div class="stage">
    <div class="boardwrap"><Board /></div>
    <Scrubber locked={following} />
  </div>
</main>

{#if live.toast}<div class="toast {live.toast.kind}">{live.toast.text}</div>{/if}

<style>
  header {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 14px;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
    position: sticky;
    top: 0;
    z-index: 5;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 700;
    letter-spacing: 0.2px;
    white-space: nowrap;
  }
  .brand img {
    height: 30px;
    width: auto;
  }
  .pill {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    padding: 3px 10px;
    border-radius: 999px;
    background: #fbe2d0;
    color: #9a4a10;
  }
  .pill.ok {
    background: #d5f0dc;
    color: #1d6b38;
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: currentColor;
  }
  .job {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-left: auto;
    min-width: 0;
    background: none;
    border: 0;
  }
  .job .nm {
    max-width: 180px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-weight: 600;
  }
  .bar {
    width: 120px;
    height: 6px;
    background: var(--line);
    border-radius: 3px;
    overflow: hidden;
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--accent);
  }
  .stopall {
    margin-left: auto;
  }
  .job + button + .stopall,
  .job + button + button.stopall {
    margin-left: 0;
  }
  main {
    display: grid;
    grid-template-columns: minmax(320px, 400px) 1fr;
    height: calc(100vh - 49px);
  }
  aside {
    display: flex;
    flex-direction: column;
    border-right: 1px solid var(--line);
    min-height: 0;
  }
  nav {
    display: flex;
    gap: 2px;
    padding: 8px 8px 0;
    border-bottom: 1px solid var(--line);
    overflow-x: auto;
    scrollbar-width: none;
  }
  nav button {
    white-space: nowrap;
    flex: none;
    border: 0;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    background: none;
    padding: 8px 9px;
    font-weight: 600;
    color: var(--muted);
  }
  nav button.on {
    color: var(--text);
    border-bottom-color: var(--accent);
  }
  .panel {
    overflow: auto;
    padding: 10px 12px 24px;
    flex: 1;
  }
  /* the job editor has the whole pane: it scrolls its own steps, with its footer below them */
  .panel.editing {
    display: flex;
    flex-direction: column;
    overflow: hidden;
    padding: 0;
  }
  .stage {
    display: flex;
    flex-direction: column;
    padding: 10px;
    min-width: 0;
    min-height: 0;
  }
  .boardwrap {
    flex: 1;
    min-height: 0;
  }
  .banner {
    background: #fdf0d5;
    border-bottom: 1px solid #e9c46a;
    padding: 8px 14px;
    font-size: 13px;
  }
  .banner button {
    margin-left: 6px;
  }
  .banner.pen {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    background: #e3f2fb;
    border-bottom-color: #3daee9;
    font-size: 14px;
  }
  .banner.pen .sw {
    width: 26px;
    height: 26px;
    border-radius: 50%;
    border: 2px solid white;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.25);
    flex: none;
  }
  .toast {
    position: fixed;
    bottom: 16px;
    left: 50%;
    transform: translateX(-50%);
    background: #31363b;
    color: white;
    padding: 8px 14px;
    border-radius: 6px;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.25);
    z-index: 10;
    max-width: 90vw;
  }
  .toast.error {
    background: var(--bad);
  }
  @media (max-width: 800px) {
    main {
      /* minmax(0, ...): the column is the screen's width, whatever's in it (rows of buttons wrap) */
      grid-template-columns: minmax(0, 1fr);
      height: auto;
    }
    main > * {
      min-width: 0;
    }
    header {
      flex-wrap: wrap;
    }
    /* the board is its own tab: the whole screen under the tabs, or not shown at all */
    main:not(.boardtab) .stage {
      display: none;
    }
    main.boardtab {
      display: flex;
      flex-direction: column;
      height: calc(100dvh - var(--head));
    }
    main.boardtab .panel {
      display: none;
    }
    main.boardtab .stage {
      flex: 1;
      min-height: 0;
      padding: 6px;
    }
    aside {
      border-right: 0;
    }
    .job .nm {
      max-width: 90px;
    }
    .bar {
      width: 60px;
    }
  }
</style>
