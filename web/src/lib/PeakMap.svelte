<script>
  import { peakMap } from "./peakmap.js";
  let { paper, drawing } = $props();
  let open = $state(false);
  let rows = $state(32), height = $state(75), detail = $state(60);
  let randomness = $state(65);
  let seed = $state(Math.random() * 100);
  const paths = $derived(open && paper ? peakMap(paper.w, paper.h, rows, height, detail, seed, randomness) : []);
  function add() {
    drawing.shapes.push(...paths);
    drawing.sel = null;
    drawing.tool = "select";
    open = false;
  }
</script>

<details bind:open>
  <summary>Peak map generator</summary>
  {#if open && paper}
    <svg viewBox={'0 0 ' + paper.w + ' ' + paper.h} aria-label="Peak map preview" role="img">
      <rect width={paper.w} height={paper.h} fill="white" />
      {#each paths as path}
        <polyline points={path.points.join(" ")} fill="none" stroke="currentColor" stroke-width="0.8" vector-effect="non-scaling-stroke" />
      {/each}
    </svg>
    <div class="grid2">
      <label for="peak-rows">Ridges · {rows}</label><input id="peak-rows" type="range" min="8" max="64" bind:value={rows} />
      <label for="peak-height">Height · {height}%</label><input id="peak-height" type="range" min="10" max="100" bind:value={height} />
      <label for="peak-random">Randomness · {randomness}%</label><input id="peak-random" type="range" min="0" max="100" bind:value={randomness} />
      <label for="peak-detail">Roughness · {detail}%</label><input id="peak-detail" type="range" min="0" max="100" bind:value={detail} />
    </div>
    <div class="row">
      <button onclick={() => seed = Math.random() * 100}>Shuffle</button>
      <button class="primary" disabled={!drawing || !paths.length} onclick={add}>Add peak map</button>
    </div>
  {/if}
</details>

<style>
  svg { width: 100%; height: 190px; background: var(--bg); margin: 6px 0; }
</style>
