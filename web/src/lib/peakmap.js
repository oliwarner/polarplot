// Page coordinates run downwards. A nearer ridge hides everything below its crest.
export function peakMap(width, height, count, relief, roughness, seed, randomness = 65) {
  if (!(width > 0 && height > 0)) return [];
  const front = [];
  const paths = [];
  const samples = 180;
  const xAt = i => width * (0.07 + 0.86 * i / samples);
  for (let row = count - 1; row >= 0; row--) {
    const depth = row / (count - 1);
    // Keep the same landscape while the slider moves. Each ridge has its own
    // height, sideways shift and phase, so a tall foreground peak can mask it.
    const noise = salt => {
      const v = Math.sin(seed + row * 78.233 + salt * 37.719) * 43758.5453;
      return 2 * (v - Math.floor(v)) - 1;
    };
    const amount = randomness / 100;
    const shift = amount * 0.14 * noise(1);
    const phase = amount * 2 * noise(2);
    const gain = 1 + amount * (0.85 * noise(3) - 0.15);
    const ridge = [];
    for (let i = 0; i <= samples; i++) {
      const x = i / samples;
      const centre = 0.5 + 0.12 * Math.sin(depth * 6 + seed) + shift;
      const envelope = Math.exp(-((x - centre) ** 2) / 0.032) * Math.sin(Math.PI * x) ** 2;
      const waves = Math.sin(22*x + 5*depth + seed + phase) + 0.55*Math.sin(49*x - 11*depth + seed*2)
        + roughness/100 * (0.5*Math.sin(90*x + 17*depth + seed*3) + 0.28*Math.sin(169*x - 9*depth));
      const baseline = 0.28 + 0.65 * depth;
      const rise = relief/100 * gain * envelope * (0.14 + 0.055*waves);
      ridge.push(height * (baseline - (baseline - 0.04) * Math.tanh(rise / (baseline - 0.04))));
    }
    let path;
    for (let i = 0; i < samples; i++) {
      let start = 0, end = 1;
      for (const nearer of front) {
        const a = nearer[i] - ridge[i], b = nearer[i+1] - ridge[i+1];
        if (a <= 0 && b <= 0) { end = 0; break; }
        if (a < 0) start = Math.max(start, a / (a-b));
        if (b < 0) end = Math.min(end, a / (a-b));
      }
      if (end <= start) { path = null; continue; }
      const point = t => [xAt(i+t), ridge[i] + t*(ridge[i+1]-ridge[i])];
      if (!path || start > 0) {
        path = { type: "path", points: [point(start)] };
        paths.push(path);
      }
      path.points.push(point(end));
      if (end < 1) path = null;
    }
    front.push(ridge);
  }
  return paths;
}
