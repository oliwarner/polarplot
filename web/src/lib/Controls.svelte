<script>
  // Drive the plotter by hand: jog, go to, tell it where the pen is, pen up/down, paper corner.
  import { live, act } from "./live.svelte.js";
  import { api } from "./api.js";
  import FreeMove from "./FreeMove.svelte";
  import { US_PER_DEG, servoDeg, servoUs } from "./geom.js";

  let step = $state(10);
  let goX = $state(""),
    goY = $state("");
  let penX = $state(""),
    penY = $state(""),
    editingPen = $state(false);

  const busy = $derived(live.spool.phase !== "idle");
  const can = $derived(live.connected && !busy);

  // the "pen is at" fields follow the pen unless you're typing in them
  $effect(() => {
    const p = live.plotter?.pen;
    if (p && !editingPen) {
      penX = p[0].toFixed(1);
      penY = p[1].toFixed(1);
    }
  });

  const jog = (dx, dy) => can && act(() => api.post("/api/plotter/jog", { dx: dx * step, dy: dy * step }));
  // ---- free move (FreeMove.svelte): opens by itself while the position is in doubt
  let freeOpen = $state(false);
  const lost = $derived(!!live.plotter && (!live.plotter.pen || !live.penOk));
  $effect(() => {
    if (lost) freeOpen = true;
  });
  const setPen = async () => {
    editingPen = false;
    await act(() => api.post("/api/plotter/set-pen", { x: +penX, y: +penY }), "Pen position set");
  };
  const goto = () =>
    act(() => api.post("/api/plotter/goto", { x: +goX, y: +goY, frame: "board" }), "Moving");
  const pen = (down) => act(() => api.post("/api/plotter/pen", { down }));
  const cradle = $derived(live.plotter?.cradle);
  const parked = $derived(!!live.plotter?.parked);
  // only once a cradle is set up in Settings (or if the gondola is parked in one, to get it out)
  const showCradle = $derived(!!live.settings?.cradle?.enabled || parked);
  const cradleSet = () => act(() => api.post("/api/plotter/cradle", { action: "set" }), "Cradle position saved");
  const cradleClear = () =>
    confirm("Forget where the cradle is?") && act(() => api.post("/api/plotter/cradle", { action: "clear" }), "Cradle forgotten");
  const park = () => act(() => api.post("/api/plotter/park"), "Parked");
  const unpark = () => act(() => api.post("/api/plotter/unpark"), "Out of the cradle");
  const inCradle = () =>
    confirm("Is the gondola sitting in its cup, with both belts just taut?") &&
    act(() => api.post("/api/plotter/in-cradle"), "Pen position reset from the cradle");
  const autoPark = (on) => act(() => api.put("/api/settings", { cradle: { auto_park: on } }), on ? "Parks after each job" : "Stays put after each job");
  async function swapMotors(e) {
    const on = e.target.checked;
    const r = await act(() => api.post("/api/plotter/command", { line: `SWAP ${on ? "ON" : "OFF"}` }));
    if (!r || String(r.reply).startsWith("error")) {
      e.target.checked = !on;
      if (r) act(() => Promise.reject(new Error(r.reply)));
    } else act(async () => r, on ? "Motors swapped: try a small jog" : "Motors back to normal: try a small jog");
  }
  // how the drivers drive the motors (firmware CHOP): quiet, or more torque so it can go faster
  const CHOPS = [["stealth", "Quiet (stealthChop), up to 100 mm/s"], ["hybrid", "Quiet when slow, strong when fast"], ["spread", "Strong always (spreadCycle), louder"]];
  async function setChop(e) {
    const mode = e.target.value;
    const r = await act(() => api.post("/api/plotter/command", { line: `CHOP ${mode.toUpperCase()}` }));
    if (!r || String(r.reply).startsWith("error")) {
      e.target.value = live.plotter?.chop ?? "stealth";
      if (r) act(() => Promise.reject(new Error(r.reply)));
    } else act(async () => r, `Motor drive: ${r.reply}`);
  }
  const paperFromPen = () => act(() => api.post("/api/plotter/paper-from-pen"), "Default paper corner set to the pen position");
  // ---- pen lift: nudge the servo by hand to find where the nib touches (gondola flat) and where it clears
  let servo = $state(null); // {gpio, up, down, down_ms, up_ms, extra} as saved on the plotter
  let servoAt = $state(null); // where we last eased it to (us)
  const loadServo = async () => {
    servo = await api.get("/api/plotter/servo").catch(() => null);
    if (servo && servoAt == null) servoAt = servo.up;
  };
  $effect(() => {
    if (live.connected) loadServo();
  });
  // which way is "toward the board" depends on how the servo is mounted: down's side of up
  const towardBoard = $derived(servo ? Math.sign(servo.down - servo.up) || 1 : 1);
  async function servoGo(us) {
    us = Math.round(Math.max(500, Math.min(2500, us)));
    const r = await act(() => api.post("/api/plotter/servo/test", { us }));
    if (r) servoAt = r.us;
  }
  const nudge = (deg) => servoGo((servoAt ?? servo.up) + deg * US_PER_DEG * towardBoard);
  async function servoSave(which) {
    const msg = which === "down" ? "Down position saved" : "Up position saved";
    const r = await act(() => api.put("/api/plotter/servo", { [which]: servoAt }), msg);
    if (r) {
      servo = r;
      servoAt = r.up; // saving lifts the pen to the (new) up position
    }
  }

  function key(e) {
    if (!can || e.target.closest("input, textarea, select")) return;
    if (freeOpen) return; // FreeMove drives the belts with the arrow keys meanwhile
    const m = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] }[e.key];
    if (m) {
      e.preventDefault();
      jog(...m);
    }
  }
</script>

<svelte:window onkeydown={key} />

<section>
  <h3>Pen position</h3>
  {#if live.plotter && !live.plotter.pen}
    <p class="warn">The plotter doesn't know where the pen is. Read it off the board ruler, type it in and press Set.</p>
  {/if}
  <div class="row">
    <label class="lbl" for="penx">Pen is at</label>
    <input id="penx" type="number" step="0.5" bind:value={penX} onfocus={() => (editingPen = true)} onkeydown={(e) => e.key === "Enter" && setPen()} />
    <input type="number" step="0.5" bind:value={penY} onfocus={() => (editingPen = true)} onkeydown={(e) => e.key === "Enter" && setPen()} />
    <button disabled={!can} onclick={setPen}>Set</button>
  </div>
  <p class="muted small">Board mm. Follows the pen; edit it to correct the plotter's idea.</p>
  {#if live.plotter?.tension && Math.min(...live.plotter.tension) < 0.2}
    <p class="warn small">A cord may be slack here: the position won't be accurate.</p>
  {/if}
</section>

<section>
  <h3>Jog</h3>
  <div class="jog">
    <div class="pad">
      <span></span><button disabled={!can} onclick={() => jog(0, -1)} aria-label="up">▲</button><span></span>
      <button disabled={!can} onclick={() => jog(-1, 0)} aria-label="left">◀</button>
      <button class="stop" onclick={() => act(() => api.post("/api/plotter/stop"))} aria-label="stop">■</button>
      <button disabled={!can} onclick={() => jog(1, 0)} aria-label="right">▶</button>
      <span></span><button disabled={!can} onclick={() => jog(0, 1)} aria-label="down">▼</button><span></span>
    </div>
    <div class="steps">
      {#each [1, 5, 10, 25, 50, 100] as s}
        <button class:on={step === s} onclick={() => (step = s)}>{s}</button>
      {/each}
      <span class="muted small">mm · arrow keys work too</span>
    </div>
  </div>
</section>

<section>
  <details class="free" bind:open={freeOpen}>
    <summary><h3>Free move</h3> <span class="muted small">lost the position? drive the belts directly</span></summary>
    <FreeMove keys={freeOpen} />
  </details>
</section>

<section>
  <h3>Go to</h3>
  <div class="row">
    <input type="number" placeholder="x" bind:value={goX} onkeydown={(e) => e.key === "Enter" && goX !== "" && goY !== "" && goto()} />
    <input type="number" placeholder="y" bind:value={goY} onkeydown={(e) => e.key === "Enter" && goX !== "" && goY !== "" && goto()} />
    <button disabled={!can || goX === "" || goY === ""} onclick={goto}>Go</button>
  </div>
  <p class="muted small">Board mm, from its top-left corner. Or right-click (long-press on a phone) the board and
    choose Move here.</p>
</section>

<section>
  <h3>Pen &amp; paper</h3>
  <div class="row wrap">
    <button disabled={!can} onclick={() => pen(false)}>Pen up</button>
    <button disabled={!can} onclick={() => pen(true)}>Pen down</button>
    <button disabled={!live.plotter?.pen} onclick={paperFromPen}>Default paper corner = pen</button>
  </div>
  <p class="muted small">Each job has its own paper; this sets where new jobs' paper starts. Jog the pen onto the
    paper's top-left corner first.</p>
  <details class="tune">
    <summary class="small">Tune the up and down positions</summary>
    {#if !servo}
      <p class="muted small">No pen lift is set up, or the plotter isn't connected.</p>
    {:else}
      <p class="small">Down <strong>{servoDeg(servo.down)}°</strong> · Up <strong>{servoDeg(servo.up)}°</strong>
        (lifts {Math.abs(servoDeg(servo.down) - servoDeg(servo.up)).toFixed(1)}°){#if servo.extra}, this pen
        {(servo.extra / US_PER_DEG).toFixed(1)}° more{/if} · now at <strong>{servoAt == null ? "?" : servoDeg(servoAt) + "°"}</strong></p>
      <div class="row wrap">
        <span class="muted small">Away</span>
        <button disabled={!can} onclick={() => nudge(-5)}>−5°</button>
        <button disabled={!can} onclick={() => nudge(-1)}>−1°</button>
        <button disabled={!can} onclick={() => nudge(-0.2)}>−0.2°</button>
        <input type="number" step="0.5" min="0" max="180" value={servoAt == null ? "" : servoDeg(servoAt)}
          onchange={(e) => servoGo(servoUs(+e.target.value))} disabled={!can} aria-label="angle in degrees" />
        <button disabled={!can} onclick={() => nudge(0.2)}>+0.2°</button>
        <button disabled={!can} onclick={() => nudge(1)}>+1°</button>
        <button disabled={!can} onclick={() => nudge(5)}>+5°</button>
        <span class="muted small">toward the board</span>
      </div>
      <div class="row wrap">
        <button disabled={!can} onclick={() => servoGo(servo.down)}>Go to down</button>
        <button disabled={!can} onclick={() => servoGo(servo.up)}>Go to up</button>
        <button disabled={!can || servoAt == null || servoAt === servo.down} onclick={() => servoSave("down")}>Save as down</button>
        <button disabled={!can || servoAt == null || servoAt === servo.up} onclick={() => servoSave("up")}>Save as up</button>
      </div>
      <p class="muted small">Down: nudge toward the board until the nib touches and the gondola sits flat against
        the paper, not pushed off it. Up: just enough to clear the paper. Saving lifts the pen to the up position.
        A pen whose holder needs more room gets an extra lift in Settings → Pens.</p>
    {/if}
  </details>
</section>

<section>
  <h3>{showCradle ? "Cradle" : "Motors"}</h3>
  {#if !showCradle}
  {:else if cradle}
    <p class="small">
      {parked ? "Parked in the cradle" : "Cradle"} at {cradle[0].toFixed(0)}, {cradle[1].toFixed(0)}.
      {parked ? "The pen position is kept through restarts and power cuts." : ""}
    </p>
    <div class="row wrap">
      {#if parked}
        <button disabled={!can} onclick={unpark}>Lift out</button>
      {:else}
        <button disabled={!can || !live.plotter?.pen} onclick={park}>Park</button>
      {/if}
      <button disabled={!can} onclick={inCradle}>It's in the cradle</button>
      <button disabled={!can} onclick={cradleClear}>Forget</button>
    </div>
    <label class="check small"><input type="checkbox" checked={!!live.settings?.cradle?.auto_park}
      onchange={(e) => autoPark(e.target.checked)} /> Park after each job</label>
    <label class="check small"><input type="checkbox" checked={live.settings?.cradle?.pen_change !== false}
      onchange={(e) => act(() => api.put("/api/settings", { cradle: { pen_change: e.target.checked } }))} />
      Rest here for pen changes</label>
    <p class="muted small">Lost the position (a power cut mid-job)? Press <strong>Release</strong> below, sit the gondola in
      the cup, turn each motor pulley by hand until its belt is just taut, then press <strong>It's in the cradle</strong>.</p>
  {:else}
    <p class="muted small">A cup on the board for the gondola to rest in. Parked there, it keeps its position
      between power-ups, and resetting the position needs no measuring. Jog the gondola down until it sits in the
      cup, then:</p>
    <div class="row"><button disabled={!can || !live.plotter?.pen} onclick={cradleSet}>The cradle is here</button></div>
  {/if}
  <div class="row wrap">
    <button disabled={!can} onclick={() => act(() => api.post("/api/plotter/command", { line: "HOLD" }), "Motors holding")}>Hold</button>
    <button disabled={!can} onclick={() => confirm("Release the motors? An unparked gondola will drop.") &&
      act(() => api.post("/api/plotter/command", { line: "RELEASE" }), "Motors released")}>Release</button>
    <span class="muted small">the motors</span>
  </div>
  <label class="check small"><input type="checkbox" checked={!!live.plotter?.swap} disabled={!can}
    onchange={(e) => swapMotors(e)} /> Left and right motors swapped</label>
  <p class="muted small">Tick this if the motor cables are in each other's driver sockets (jogging left
    moves the pen right). It's saved on the plotter. Check it afterwards with a small jog.</p>
  {#if live.plotter?.chop}
    <label class="small" for="chop">Motor drive</label>
    <select id="chop" value={live.plotter.chop} disabled={!can} onchange={(e) => setChop(e)}>
      {#each CHOPS as [m, label]}<option value={m}>{label}</option>{/each}
    </select>
    <p class="muted small">Quiet drive loses strength with speed. The strong modes keep it, so drawing and travel can go up to
      {live.plotter.chop === "stealth" ? 160 : live.plotter.max_speed} mm/s (set the speeds in Settings). Saved on the plotter.
      Try a fast test card first: if lines come out shifted, it's losing steps.</p>
  {/if}
</section>

<style>
  .jog {
    display: flex;
    gap: 16px;
    align-items: center;
    flex-wrap: wrap;
  }
  .pad {
    display: grid;
    grid-template-columns: repeat(3, 48px);
    grid-template-rows: repeat(3, 44px);
    gap: 4px;
  }
  .pad button {
    font-size: 18px;
    padding: 0;
  }
  .pad .stop {
    color: var(--bad);
  }
  .steps {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    align-items: center;
    max-width: 200px;
  }
  .steps button {
    min-width: 40px;
  }
  .steps button.on {
    background: var(--accent);
    border-color: var(--accent);
    color: white;
  }
  .lbl {
    min-width: 64px;
  }
  .free summary {
    cursor: pointer;
    display: flex;
    align-items: baseline;
    gap: 10px;
    list-style: none;
  }
  .free summary::-webkit-details-marker {
    display: none;
  }
  .free summary h3 {
    margin: 0;
  }
  .free summary::before {
    content: "▸";
    color: var(--muted, #888);
  }
  .free[open] summary::before {
    content: "▾";
  }

  input[type="number"] {
    width: 76px;
  }
  .check {
    display: flex;
    gap: 6px;
    align-items: center;
    margin: 8px 0;
  }
  .tune {
    margin-top: 8px;
  }
  .tune summary {
    cursor: pointer;
    color: var(--muted, inherit);
  }
  .tune[open] summary {
    margin-bottom: 6px;
  }
</style>
