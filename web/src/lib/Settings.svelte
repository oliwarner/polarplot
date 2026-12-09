<script>
  // Hub settings, in three sub-tabs: the hardware (plotter, board, cradle, calibration, firmware),
  // the pens, and how jobs run (paper, speeds, notifications, the network printer).
  import { live, act, toast } from "./live.svelte.js";
  import { api } from "./api.js";
  import Calibration from "./Calibration.svelte";
  import PenPresets from "./PenPresets.svelte";

  let s = $state(structuredClone($state.snapshot(live.settings)));
  s.jog.move ??= 40;
  s.cradle ??= { enabled: false, auto_park: false, slack: 5, pen_change: true };
  s.cradle.enabled ??= false;
  s.notify ??= { url: "", pen_change: true, job_end: true };
  s.printer ??= { enabled: true, name: "Polar Plot", port: 8631, style: "auto", margin: 10 };
  const pr = $derived(live.printer);

  // the sub-tab, remembered in this browser
  const SUBS = [["hardware", "Hardware"], ["pens", "Pens"], ["jobs", "Jobs"]];
  let sub = $state("hardware");
  try {
    const v = localStorage.getItem("polarplot.settingsTab");
    if (SUBS.some(([k]) => k === v)) sub = v;
  } catch {}
  function pick(k) {
    sub = k;
    try {
      localStorage.setItem("polarplot.settingsTab", k);
    } catch {}
  }

  // new jobs start on the paper of the last job made (the hub keeps it in settings.paper)
  const last = $derived(live.settings.paper);

  // the form's fields, minus what other places keep (the last-used paper, pens)
  const form = (o) => {
    const { paper, pen_presets, last_pen, ...rest } = $state.snapshot(o);
    return JSON.stringify(rest);
  };
  let saved = $state(form(s));
  const dirty = $derived(form(s) !== saved);
  const fw = $derived(live.firmware);
  const upd = $derived(fw?.update ?? { stage: "idle" });
  const updating = $derived(["uploading", "restarting"].includes(upd.stage));
  const ago = (t) => (t ? `${Math.max(0, Math.round(Date.now() / 1000 - t))} s ago` : "never");
  async function updateFirmware() {
    if (!confirm(`Update the plotter's firmware from ${fw.plotter} to ${fw.local}?\n\nIt restarts (about 15 s); the motors hold the pen meanwhile. A build that doesn't start is rolled back automatically.`)) return;
    await act(() => api.post("/api/firmware/update"));
  }

  // this browser's own notifications (only allowed on https or localhost pages)
  const canNotify = typeof Notification !== "undefined" && window.isSecureContext;
  let perm = $state(canNotify ? Notification.permission : "unavailable");
  async function allow() {
    perm = await Notification.requestPermission();
  }
  async function testNotify() {
    if (!(await save())) return;
    const r = await act(() => api.post("/api/notify/test"));
    if (r) toast(r.pushed ? "Sent: check your phone (and this page)" : "Sent to the open pages (no push URL set)");
  }

  async function save() {
    const { paper, ...upd } = $state.snapshot(s);   // don't put back a stale last-used paper
    const r = await act(() => api.put("/api/settings", upd), "Settings saved");
    if (r) {
      s = structuredClone(r);
      saved = form(s);
    }
    return r;
  }
</script>

<div class="subs" role="tablist" aria-label="Settings">
  {#each SUBS as [k, label]}
    <button role="tab" aria-selected={sub === k} class:on={sub === k} onclick={() => pick(k)}>{label}</button>
  {/each}
</div>

{#if sub === "hardware"}
<section>
  <h3>Plotter</h3>
  <div class="grid2">
    <label for="host">Address</label><input id="host" bind:value={s.plotter.host} />
    <label for="port">Port</label><input id="port" type="number" bind:value={s.plotter.port} />
  </div>
  <p class="muted small">
    {live.connected ? `Connected to ${live.address}` : `Not connected${live.error ? `: ${live.error}` : ""}`}
  </p>
</section>

<section>
  <h3>Board and motors</h3>
  <div class="grid2">
    <label for="bw">Board width × height (mm)</label>
    <div class="row"><input id="bw" type="number" bind:value={s.board.w} /><input type="number" bind:value={s.board.h} /></div>
    <label for="js">Jog speed (mm/s)</label><input id="js" type="number" bind:value={s.jog.speed} />
    <label for="ms">Go to / move speed (mm/s)</label><input id="ms" type="number" bind:value={s.jog.move} />
  </div>
  <p class="muted small">Motor positions come from the plotter (calibration below corrects them):
    {live.motors.map((m) => `(${m[0]}, ${m[1]})`).join(" and ")}.</p>
</section>

<section>
  <h3>Cradle</h3>
  <label class="small"><input type="checkbox" bind:checked={s.cradle.enabled} /> There's a cradle on the board</label>
  <p class="muted small">A cup the gondola rests in between jobs and at pen changes, so its position survives power
    cuts. When this is on, the Control tab has the cradle controls (setting where it is, parking).</p>
</section>

<Calibration />

<section>
  <h3>Plotter firmware</h3>
  {#if fw}
    <div class="grid2">
      <span>Running</span><code>{fw.plotter ?? "unknown"}{fw.boot ? `  (boot #${fw.boot})` : ""}</code>
      <span>In the project</span><code>{fw.local ?? "not found"}</code>
      <span>Last announced</span><span class="small">{fw.announce ? `${fw.announce.ip}:${fw.announce.port}, ${ago(fw.announce.seen)}` : "not heard yet"}</span>
    </div>
    {#if updating}
      <div class="bar"><span style="width:{upd.pct}%"></span></div>
      <p class="small muted">{upd.stage === "uploading" ? "Sending files…" : "Restarting the plotter…"}</p>
    {:else if upd.stage === "done"}
      <p class="small">✓ Updated.</p>
    {:else if upd.stage === "failed"}
      <p class="warn small">Update failed: {upd.error}</p>
    {/if}
    <div class="row">
      <button disabled={!live.connected || updating || live.spool.phase !== "idle" || !fw.local || fw.plotter === fw.local} onclick={updateFirmware}>
        {fw.plotter === fw.local ? "Up to date" : "Update firmware"}
      </button>
    </div>
    <p class="muted small">Sends agent.py, server.py and homing.py from the project folder over Wi-Fi. boot.py, main.py and fwsafe.py
      (the safety net that rolls a bad update back) only change over USB.</p>
  {/if}
  <p class="muted small">Updates carry a key, so nobody else on the network can replace the firmware. The hub made it
    on its first run, in <code>firmware/fw_key.py</code>; the plotter needs the same file (copied over USB at
    first install).</p>
</section>
{:else if sub === "pens"}
<PenPresets />
{:else}
<section>
  <h3>Paper</h3>
  <div class="grid2">
    <span>Default for new jobs</span><span>Last used</span>
    <span>That's now</span>
    <span>{last.preset === "Custom" ? "Custom" : last.preset}, {last.w} × {last.h} mm, top-left at ({last.x}, {last.y})</span>
  </div>
  <p class="muted small">Each job keeps its own paper, chosen when you make it. The next new job starts with the last
    one's, so a sheet left on the board doesn't have to be set up again.</p>
</section>

<section>
  <h3>Speeds</h3>
  <div class="grid2">
    <label for="fd">Drawing (mm/s)</label><input id="fd" type="number" step="1" min="1" bind:value={s.speeds.draw} />
    <label for="ft">Travel, pen up (mm/s)</label><input id="ft" type="number" step="1" min="1" bind:value={s.speeds.travel} />
  </div>
  <p class="muted small">Every job draws and travels at these, unless a pen sets its own drawing speed. The firmware
    caps everything at {live.plotter?.max_speed ?? 150} mm/s.</p>
</section>

<section>
  <h3>Notifications</h3>
  <p class="muted small">When a multi-pen job needs the next pen, or a job finishes, every open Polar Plot page chimes
    and shows it.</p>
  {#if perm === "granted"}
    <p class="small">This browser shows system notifications too.</p>
  {:else if perm === "unavailable"}
    <p class="muted small">Browsers only allow system notifications from https pages, so for a phone in your pocket
      use a push service: install <a href="https://ntfy.sh" target="_blank" rel="noreferrer">ntfy</a>, subscribe to a
      topic with a hard-to-guess name, and put its address here.</p>
  {:else if perm !== "denied"}
    <p><button onclick={allow}>Show system notifications in this browser</button></p>
  {/if}
  <div class="grid2">
    <label for="nurl">Push URL</label>
    <input id="nurl" placeholder="https://ntfy.sh/a-secret-topic" bind:value={s.notify.url} />
  </div>
  <label class="check"><input type="checkbox" bind:checked={s.notify.pen_change} /> Pen changes</label>
  <label class="check"><input type="checkbox" bind:checked={s.notify.job_end} /> Jobs finishing (or stopping by themselves)</label>
  <div class="row"><button onclick={testNotify}>Save and send a test</button></div>
</section>

<section>
  <h3>Network printer</h3>
  <label class="check"><input type="checkbox" bind:checked={s.printer.enabled} /> Phones and computers can print to the plotter</label>
  {#if s.printer.enabled}
    <div class="grid2">
      <label for="pn">Printer name</label><input id="pn" bind:value={s.printer.name} />
      <label for="ps">Style for pictures</label>
      <select id="ps" bind:value={s.printer.style}>
        <option value="auto">automatic</option>
        <option value="contour">contour</option><option value="hatch">hatch</option>
        <option value="halftone">halftone</option><option value="fuzz">linear fuzz</option>
        <option value="centreline">handwriting (single line)</option>
      </select>
      <label for="pm">Margin (mm)</label><input id="pm" type="number" step="1" bind:value={s.printer.margin} />
    </div>
    <p class="muted small">
      {#if pr?.state === "running"}Printing to “{pr.name}” works from any device on the network: no driver needed (AirPrint, Android, Windows, Linux).
      {:else if pr?.state === "unavailable" || pr?.state === "failed"}<span class="warn">The printer isn't running: {pr.error}</span>
      {:else}The printer is starting…{/if}
      Nothing prints by itself: each page becomes a draft job on paper of the size you printed on. PDFs keep their lines, so
      text and drawings plot as real strokes. Pictures and iPhone pages use the style above (automatic: contour
      for line art, hatch for photos).
    </p>
  {/if}
</section>
{/if}

{#if sub !== "pens"}
  <div class="savebar" class:dirty>
    <span class="small muted">{dirty ? "Unsaved changes" : "All saved"}</span>
    <button class="primary" disabled={!dirty} onclick={save}>Save settings</button>
  </div>
{/if}

<style>
  code {
    font-size: 12px;
  }
  .bar {
    height: 6px;
    background: var(--line);
    border-radius: 3px;
    overflow: hidden;
    margin: 6px 0 2px;
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--accent);
  }
  .check {
    display: flex;
    gap: 8px;
    align-items: center;
    margin-bottom: 8px;
  }
  .subs {
    display: flex;
    gap: 2px;
    padding: 2px;
    margin-bottom: 4px;
    background: var(--bg);
    border: 1px solid var(--line);
    border-radius: 7px;
  }
  .subs button {
    flex: 1;
    border: 0;
    background: none;
    border-radius: 5px;
    padding: 5px 8px;
    color: var(--muted);
    font-weight: 600;
  }
  .subs button.on {
    background: var(--panel);
    color: var(--text);
    box-shadow: 0 0 0 1px var(--line);
  }
  /* stays at the bottom of the scrolling panel (which has 24px of bottom padding) */
  .savebar {
    position: sticky;
    bottom: -24px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin: 12px -12px -24px;
    padding: 8px 12px 10px;
    background: var(--panel);
    border-top: 1px solid var(--line);
  }
  input[type="number"] {
    width: 80px;
  }
</style>
