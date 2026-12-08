<script>
  // Free move: drive the belts themselves, with no position and no safety checks, to bring a lost gondola
  // (after a power cut) back to a spot you can read, or to the saved target, and set the position there.
  // Used by the Recover tab and by Control.
  import { live, act } from "./live.svelte.js";
  import { api } from "./api.js";

  let { keys = false } = $props(); // arrow keys drive the belts while this is true

  const can = $derived(live.connected && live.spool.phase === "idle");
  let step = $state(10);
  // belt lengths, + = out. Both in lifts the pen; one in and one out swings it towards the shorter belt.
  const jog = (a, b) => can && act(() => api.post("/api/plotter/free-jog", { a: a * step, b: b * step }));
  const DIRS = { ArrowUp: [-1, -1], ArrowDown: [1, 1], ArrowLeft: [-1, 1], ArrowRight: [1, -1] };
  function key(e) {
    if (!keys || !can || e.target.closest("input, textarea, select")) return;
    const d = DIRS[e.key];
    if (d) {
      e.preventDefault();
      jog(...d);
    }
  }

  // the target: a mark on the board, set once, to bring the gondola back to
  const target = $derived(live.settings?.target ?? null);
  let editing = $state(false);
  let tX = $state(""),
    tY = $state("");
  function startTarget() {
    const p = live.plotter?.pen;
    [tX, tY] = target ? [target.x, target.y] : p && live.penOk ? [p[0].toFixed(1), p[1].toFixed(1)] : ["", ""];
    editing = true;
  }
  async function saveTarget() {
    const r = await act(() => api.put("/api/settings", { target: { x: +tX, y: +tY } }), "Target saved");
    if (r) editing = false;
  }
  async function removeTarget() {
    if (await act(() => api.put("/api/settings", { target: null }), "Target removed")) editing = false;
  }
  const atTarget = () =>
    act(() => api.post("/api/plotter/set-pen", { x: target.x, y: target.y }), "Pen position set from the target");
</script>

<svelte:window onkeydown={key} />

{#if target}
  <p class="small">Steer the gondola by its belts until the pen sits on your target mark at
    <strong>{target.x}, {target.y}</strong>, then:</p>
  <div class="row wrap">
    <button class="primary" disabled={!can} onclick={atTarget}>It's at the target</button>
    <button class="link small" onclick={startTarget}>change the target</button>
  </div>
{:else}
  <p class="small">Steer the gondola by its belts to a spot you can read easily, then type where it is into
    <strong>Pen is at</strong> and press <strong>Set</strong>. Or <button class="link small" onclick={startTarget}>set up
    a target</button>: a mark on the board you bring it back to, so next time it's one button and nothing to type.</p>
{/if}
{#if editing}
  <div class="row wrap">
    <label class="lbl small" for="tx">Target</label>
    <input id="tx" type="number" step="0.5" bind:value={tX} placeholder="x" />
    <input type="number" step="0.5" bind:value={tY} placeholder="y" />
    <button disabled={tX === "" || tY === ""} onclick={saveTarget}>Save</button>
    <button class="link small" onclick={() => (editing = false)}>cancel</button>
    {#if target}<button class="link small" onclick={removeTarget}>remove</button>{/if}
  </div>
  <p class="muted small">Board mm. Mark a point that's easy to reach (a pencil cross, a pin, a sticker), not too high
    and away from the edges. It starts at where the pen is now, if the plotter knows.</p>
{/if}

<div class="jog">
  <div class="pad">
    <span></span><button disabled={!can} onclick={() => jog(-1, -1)} aria-label="both belts in (up)" title="both belts in">▲</button><span></span>
    <button disabled={!can} onclick={() => jog(-1, 1)} aria-label="left belt in, right out" title="left belt in, right belt out">◀</button>
    <button class="stop" onclick={() => act(() => api.post("/api/plotter/stop"))} aria-label="stop">■</button>
    <button disabled={!can} onclick={() => jog(1, -1)} aria-label="left belt out, right in" title="left belt out, right belt in">▶</button>
    <span></span><button disabled={!can} onclick={() => jog(1, 1)} aria-label="both belts out (down)" title="both belts out">▼</button><span></span>
  </div>
  <div class="steps">
    {#each [1, 5, 10, 25, 50] as s}
      <button class:on={step === s} onclick={() => (step = s)}>{s}</button>
    {/each}
    <span class="muted small">mm of belt{keys ? " · arrow keys too" : ""}</span>
  </div>
</div>
<div class="row wrap belts">
  <span class="lbl small">Left belt</span>
  <button disabled={!can} onclick={() => jog(-1, 0)}>In</button>
  <button disabled={!can} onclick={() => jog(1, 0)}>Out</button>
  <span class="lbl small">Right belt</span>
  <button disabled={!can} onclick={() => jog(0, -1)}>In</button>
  <button disabled={!can} onclick={() => jog(0, 1)}>Out</button>
</div>
<p class="warn small">No safety checks: nothing stops the pen at the board's edge, at a motor or at the belt stops.
  Use small steps and watch it.</p>
<p class="muted small">The arrows are belt moves, so they only roughly match up, down, left and right: near the top or
  the sides the pen goes off at an angle. Each press moves at most 50 mm of belt, slowly.</p>

<style>
  .jog {
    display: flex;
    gap: 16px;
    align-items: center;
    flex-wrap: wrap;
    margin: 10px 0;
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
  .belts {
    align-items: center;
  }
  input[type="number"] {
    width: 76px;
  }
</style>
