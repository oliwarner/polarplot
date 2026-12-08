<script>
  // Recover: the tab that appears while the pen position is lost or in doubt (after a restart or a power
  // cut). Only what's needed to get it back: free belt moves to the target (or any readable spot), and the
  // quick ways out (the position is right; it's in the cradle).
  import { live, act } from "./live.svelte.js";
  import { api } from "./api.js";
  import FreeMove from "./FreeMove.svelte";

  const can = $derived(live.connected && live.spool.phase === "idle");
  const known = $derived(!!live.plotter?.pen); // it has a position, but maybe a stale one
  const cradle = $derived(live.plotter?.cradle && (live.settings?.cradle?.enabled || live.plotter?.parked));
  let x = $state(""),
    y = $state("");
  const setPen = () => act(() => api.post("/api/plotter/set-pen", { x: +x, y: +y }), "Pen position set");
</script>

<section>
  <h3>Find the pen again</h3>
  <p class="small">{!known
    ? "The plotter doesn't know where the pen is."
    : live.penLost === "release"
      ? "The motors were released, so the gondola may have dropped or slid: the pen may not be where the plotter thinks."
      : "The plotter restarted, so the pen may not be where it thinks (a power cut lets the gondola drop)."}</p>
  {#if known}
    <div class="row wrap">
      <button disabled={!can} onclick={() => act(() => api.post("/api/plotter/confirm-pen"), "Pen position confirmed")}>
        It hasn't moved: the position is right</button>
    </div>
  {/if}
  {#if cradle}
    <div class="row wrap">
      <button disabled={!can} onclick={() => act(() => api.post("/api/plotter/in-cradle"), "Pen position reset from the cradle")}>
        It's in the cradle</button>
      <span class="muted small">with both belts just taut</span>
    </div>
  {/if}
</section>

<section>
  <h3>Move it to a known spot</h3>
  <FreeMove keys={true} />
</section>

<section>
  <h3>Or say where it is</h3>
  <div class="row wrap">
    <label class="lbl small" for="rx">Pen is at</label>
    <input id="rx" type="number" step="0.5" bind:value={x} placeholder="x" onkeydown={(e) => e.key === "Enter" && x !== "" && y !== "" && setPen()} />
    <input type="number" step="0.5" bind:value={y} placeholder="y" onkeydown={(e) => e.key === "Enter" && x !== "" && y !== "" && setPen()} />
    <button disabled={!can || x === "" || y === ""} onclick={setPen}>Set</button>
  </div>
  <p class="muted small">Board mm, read off the ruler. Or right-click (long-press) the board where the pen is and choose
    <strong>The pen is here</strong>.</p>
</section>

<style>
  .lbl {
    min-width: 64px;
  }
  input[type="number"] {
    width: 76px;
  }
</style>
