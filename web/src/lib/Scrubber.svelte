<script>
  // Time slider + play for the preview on the board.
  import { ui, fmtTime } from "./live.svelte.js";
  let { locked = false } = $props(); // locked = following a live print

  let playing = $state(false);
  let speed = $state(20);

  $effect(() => {
    if (!playing || locked || !ui.preview) return;
    let last = performance.now(),
      id;
    const tick = (now) => {
      ui.t = Math.min(ui.preview.total, ui.t + ((now - last) / 1000) * speed);
      last = now;
      if (ui.t >= ui.preview.total) playing = false;
      else id = requestAnimationFrame(tick);
    };
    id = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(id);
  });

  function toggle() {
    if (!playing && ui.t >= ui.preview.total) ui.t = 0;
    playing = !playing;
  }
</script>

{#if ui.preview}
  <div class="scrub">
    <button disabled={locked} onclick={toggle} aria-label="play">{playing ? "❚❚" : "▶"}</button>
    <input type="range" min="0" max={ui.preview.total} step="0.01" bind:value={ui.t} disabled={locked} oninput={() => (playing = false)} />
    <select bind:value={speed} disabled={locked}>
      {#each [1, 5, 20, 100, 500] as s}<option value={s}>{s}×</option>{/each}
    </select>
    <span class="time">{fmtTime(ui.t)} / {fmtTime(ui.preview.total)}</span>
    <label class="small"><input type="checkbox" bind:checked={ui.showTravel} /> travel</label>
  </div>
{/if}

<style>
  .scrub {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 2px 0;
  }
  input[type="range"] {
    flex: 1;
    min-width: 80px;
  }
  .time {
    font-variant-numeric: tabular-nums;
    font-size: 12px;
    color: var(--muted);
    white-space: nowrap;
  }
</style>
