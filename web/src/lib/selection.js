// Groups are metadata on ordinary drawing shapes, so the plotter still sees each stroke.
export function select(d, indices) {
  const chosen = new Set(indices);
  const groups = new Set(indices.map(i => d.shapes[i].group).filter(Boolean));
  d.selected = d.shapes.flatMap((s, i) => chosen.has(i) || groups.has(s.group) ? [i] : []);
  d.sel = d.selected[0] ?? null;
}

export function nextGroup(d) {
  return 1 + d.shapes.reduce((max, s) => Math.max(max, s.group || 0), 0);
}

export function addGroup(d, paths) {
  const group = nextGroup(d);
  const first = d.shapes.length;
  d.shapes.push(...paths.map(path => ({ ...path, group })));
  select(d, [first]);
  d.tool = "select";
}
