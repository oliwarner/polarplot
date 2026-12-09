// The same safe-area rule as the firmware and plotmodel.py: a freely hanging pen keeps both cords
// taut only where each carries between MIN and MAX times the gondola's weight.
export const MIN_TENSION = 0.2;
export const MAX_TENSION = 5.0;

export function safe(motors, x, y) {
  const [[ax, ay], [bx, by]] = motors;
  const la = Math.hypot(x - ax, y - ay),
    lb = Math.hypot(x - bx, y - by);
  if (la < 1 || lb < 1) return false;
  const uax = (ax - x) / la,
    uay = (ay - y) / la,
    ubx = (bx - x) / lb,
    uby = (by - y) / lb;
  const det = uax * uby - ubx * uay;
  if (Math.abs(det) < 1e-6) return false;
  const ta = ubx / det,
    tb = -uax / det;
  return Math.min(ta, tb) >= MIN_TENSION && Math.max(ta, tb) <= MAX_TENSION;
}

// A small canvas, one pixel per `step` mm of board, red where the cords would go slack.
export function safeMask(motors, board, step = 4) {
  const w = Math.ceil(board.w / step),
    h = Math.ceil(board.h / step);
  const c = new OffscreenCanvas(w, h);
  const ctx = c.getContext("2d");
  const img = ctx.createImageData(w, h);
  for (let j = 0; j < h; j++)
    for (let i = 0; i < w; i++) {
      if (!safe(motors, (i + 0.5) * step, (j + 0.5) * step)) {
        const k = (j * w + i) * 4;
        img.data[k] = 237;
        img.data[k + 1] = 21;
        img.data[k + 2] = 21;
        img.data[k + 3] = 34;
      }
    }
  ctx.putImageData(img, 0, 0);
  return { canvas: c, step };
}

// Paper presets in the same shape as the hub's.
export const MODES = [
  ["hatch", "Hatch"],
  ["contour", "Contour"],
  ["both", "Hatch + contour"],
  ["halftone", "Halftone"],
  ["fuzz", "Linear fuzz"],
  ["radial", "Radial fuzz"],
  ["centreline", "Handwriting"],
  ["oneline", "One line"],
  ["oneline_lifts", "One line with lifts"],
  ["neat", "Colour in: neat"],
  ["contour_fill", "Colour in: following the shape"],
  ["scrub", "Colour in: scrubbed"],
];

// The pen lift's servo, in degrees: a hobby servo turns about 180° over 500..2500 µs pulses. People
// think in how far it turns, so that's what's shown; the plotter is told µs.
export const US_PER_DEG = 2000 / 180;
export const servoDeg = (us) => Math.round(((us - 500) / US_PER_DEG) * 10) / 10;
export const servoUs = (deg) => Math.round(500 + deg * US_PER_DEG);
