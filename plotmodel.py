"""plotmodel.py - the "what will the machine do, and when" model + preview renderer.
No GUI toolkit in here, so it can be tested headless.

Program  : turns paths into G-code ops and works out when each line finishes, so
           you can ask "where is the pen at time t?" (used for scrubbing, playback,
           and for estimating position between acks while streaming).
Renderer : draws the state at time t into a numpy BGR image.
"""
import math

import cv2
import numpy as np

import img2gcode as ig

PEN_DELAY = 0.26   # seconds per pen up/down (the firmware eases the servo: SERVO_DOWN_MS, SERVO_UP_MS)


class Program:
    def __init__(self, paths, width, height, speed, travel, pen_mm=0.5):     # speeds in mm/s
        self.paths = [np.asarray(p, float) for p in paths if len(p) >= 2]
        self.W, self.H, self.pen_mm = float(width), float(height), pen_mm
        self.ops = ig.program_ops(self.paths, speed, travel)
        self.lines = [ig.op_text(o) for o in self.ops]
        n = len(self.ops)
        self.end_t = np.zeros(n)
        self.end_xy = np.zeros((n, 2))
        self.pen_down = np.zeros(n, bool)
        self.kind = np.zeros(n, np.int8)          # 0 other, 1 travel (G0), 2 draw (G1)
        self.stroke = np.full(n, -1, int)         # stroke index each G0/G1 belongs to
        self.pt = np.zeros(n, int)                # index of the point a G1 line moves TO
        g0, last_g1 = [], []
        t, x, y, pen, s, j = 0.0, 0.0, 0.0, False, -1, 0
        for i, op in enumerate(self.ops):
            k = op[0]
            if k in ("G0", "G1"):
                nx, ny, f = op[1], op[2], op[3]
                t += math.hypot(nx - x, ny - y) / (f / 60.0)
                x, y = nx, ny
                if k == "G0":
                    s += 1; j = 0
                    g0.append(i); last_g1.append(-1)
                    self.kind[i] = 1
                else:
                    j += 1
                    last_g1[s] = i
                    self.kind[i] = 2
                    self.pt[i] = j
                self.stroke[i] = s
            elif k == "M3":
                t += PEN_DELAY; pen = True
            elif k == "M5":
                t += PEN_DELAY; pen = False
            self.end_t[i], self.end_xy[i], self.pen_down[i] = t, (x, y), pen
        n_strokes = len(self.paths)
        self.g0_line = np.array(g0)                       # n_strokes + 1 (last = return home)
        self.stroke_end = np.array(last_g1[:n_strokes])   # last G1 line of each stroke
        self.total = float(self.end_t[-1]) if n else 0.0
        self.draw_len = sum(ig.path_length(p) for p in self.paths)

    def locate(self, t):
        """-> (index of line in progress, (x,y), pen_down). Index == len(ops) when finished."""
        n = len(self.ops)
        i = int(np.searchsorted(self.end_t, t, "right"))
        if i >= n:
            return n, self.end_xy[-1].copy(), False
        t0 = self.end_t[i - 1] if i > 0 else 0.0
        p0 = self.end_xy[i - 1] if i > 0 else np.zeros(2)
        dur = self.end_t[i] - t0
        f = (t - t0) / dur if dur > 0 else 1.0
        return i, p0 + (self.end_xy[i] - p0) * min(max(f, 0.0), 1.0), bool(self.pen_down[i])

    def time_after_lines(self, count):
        """Time at which the first `count` lines have completed."""
        return 0.0 if count <= 0 else float(self.end_t[min(count, len(self.ops)) - 1])


INK = (45, 45, 45)
LIVE_INK = (190, 90, 15)
TRAVEL = (190, 170, 255)
GHOST = (222, 222, 222)
MARK = (40, 40, 230)
PEN_NOW = (60, 160, 40)           # where the machine says the pen really is
PAPER = (255, 255, 255)
# Colours that follow the light / dark theme (BGR). The paper and the ink stay the same in both.
PALETTES = {
    False: dict(outside=(236, 236, 236), board=(246, 248, 250), unsafe=(232, 232, 250), grid=(225, 225, 225),
                label=(150, 150, 150), border=(170, 170, 170), paper_edge=(150, 150, 150), motor=(80, 80, 80),
                area=(205, 175, 120)),
    True: dict(outside=(26, 26, 26), board=(43, 43, 45), unsafe=(58, 52, 88), grid=(62, 62, 64),
               label=(150, 150, 150), border=(100, 100, 100), paper_edge=(120, 120, 120), motor=(205, 205, 205),
               area=(225, 175, 90)),
}
MIN_TENSION = 0.2                 # keep in step with the firmware (agent.py)
MAX_TENSION = 5.0


def make_safe(motors):
    """safe(x, y) -> True where both cords stay taut for a freely hanging pen (same rule as the
    firmware: each cord's tension, in gondola weights, must be within MIN..MAX_TENSION)."""
    (ax, ay), (bx, by) = motors

    def safe(x, y):
        la, lb = math.hypot(x - ax, y - ay), math.hypot(x - bx, y - by)
        if la < 1 or lb < 1:
            return False
        uax, uay, ubx, uby = (ax - x) / la, (ay - y) / la, (bx - x) / lb, (by - y) / lb
        det = uax * uby - ubx * uay
        if abs(det) < 1e-6:
            return False
        ta, tb = ubx / det, -uax / det
        return MIN_TENSION <= min(ta, tb) and max(ta, tb) <= MAX_TENSION
    return safe


def safe_array(motors, xs, ys):
    """Vectorised make_safe(): boolean array, True where the pen position is safe."""
    (ax, ay), (bx, by) = motors
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    la, lb = np.hypot(xs - ax, ys - ay), np.hypot(xs - bx, ys - by)
    with np.errstate(divide="ignore", invalid="ignore"):
        uax, uay, ubx, uby = (ax - xs) / la, (ay - ys) / la, (bx - xs) / lb, (by - ys) / lb
        det = uax * uby - ubx * uay
        ta, tb = ubx / det, -uax / det
        ok = (la >= 1) & (lb >= 1) & (np.abs(det) >= 1e-6)
        ok &= (np.minimum(ta, tb) >= MIN_TENSION) & (np.maximum(ta, tb) <= MAX_TENSION)
    return ok


class Renderer:
    """Draws the machine's world (the whole board, the paper on it, the drawing on that) in board mm.

    setup(prog, size, src, world) where world is a dict:
      board=(w, h) mm | origin=(x, y) board position of the drawing's (0, 0) | paper=(x, y, w, h)
      view="board" | "paper" | "drawing" | motors=((ax, ay), (bx, by)) | prog may be None
    """

    def __init__(self):
        self.prog = None
        self.size = (0, 0)
        self._base = {}
        self.world = None
        self.c = PALETTES[False]

    def setup(self, prog, size, src=None, world=None):
        self.prog, self.size, self.src = prog, size, src
        self.world = world or dict(board=(600, 1200), origin=(0, 0), paper=None, view="drawing", motors=None)
        self.c = PALETTES[bool(self.world.get("dark"))]
        self._base = {}
        wd = self.world
        self.origin = np.array(wd["origin"], float)
        bw, bh = wd["board"]
        if wd["view"] == "paper" and wd.get("paper"):
            px, py, pw, ph = wd["paper"]
            vx0, vy0, vw, vh = px - 15, py - 15, pw + 30, ph + 30
        elif wd["view"] == "drawing" and prog is not None:
            vx0, vy0, vw, vh = self.origin[0] - 10, self.origin[1] - 10, prog.W + 20, prog.H + 20
        else:
            vx0, vy0, vw, vh = -12, -12, bw + 24, bh + 24
        w, h = size
        m = 6
        self.sc = max(1e-6, min((w - 2 * m) / vw, (h - 2 * m) / vh))
        self.off = np.array([(w - vw * self.sc) / 2 - vx0 * self.sc, (h - vh * self.sc) / 2 - vy0 * self.sc])
        if prog is not None:
            self.px = [self._px(p) for p in prog.paths]
            ends = [np.zeros(2)] + [p[-1] for p in prog.paths]
            starts = [p[0] for p in prog.paths] + [np.zeros(2)]
            self.tpx = [self._px(np.array([a, b])) for a, b in zip(ends, starts)]
            self.thick = max(1, int(round(prog.pen_mm * self.sc)))
        else:
            self.px, self.tpx, self.thick = [], [], 1

    def _bpx(self, pts):
        """board mm -> 1/16-pixel integer coordinates (cv2 shift=4)"""
        return np.round((np.asarray(pts, float) * self.sc + self.off) * 16).astype(np.int32)

    def _px(self, pts):
        """drawing mm -> 1/16-pixel integer coordinates"""
        return self._bpx(np.asarray(pts, float) + self.origin)

    def _ipx(self, bx, by):
        return int(round(bx * self.sc + self.off[0])), int(round(by * self.sc + self.off[1]))

    def _paper(self, show_src):
        w, h = self.size
        wd = self.world
        img = np.full((h, w, 3), self.c["outside"], np.uint8)
        bw, bh = wd["board"]
        x0, y0 = self._ipx(0, 0)
        x1, y1 = self._ipx(bw, bh)
        cv2.rectangle(img, (x0, y0), (x1, y1), self.c["board"], -1)
        if wd.get("motors"):                              # shade where the cords would go slack
            st = 3
            xa, xb, ya, yb = max(x0, 0), min(x1, w), max(y0, 0), min(y1, h)
            if xa < xb and ya < yb:
                xs, ys = np.arange(xa, xb, st), np.arange(ya, yb, st)
                gx, gy = np.meshgrid((xs - self.off[0]) / self.sc, (ys - self.off[1]) / self.sc)
                bad = (~safe_array(wd["motors"], gx, gy)).astype(np.uint8)
                big = cv2.resize(bad, (bad.shape[1] * st, bad.shape[0] * st), interpolation=cv2.INTER_NEAREST)
                big = big[:yb - ya, :xb - xa]
                roi = img[ya:ya + big.shape[0], xa:xa + big.shape[1]]
                roi[big == 1] = self.c["unsafe"]
        # a ruler every 100 mm so positions can be read off (and matched to the real board)
        for mm in range(0, int(bw) + 1, 100):
            cx, _ = self._ipx(mm, 0)
            cv2.line(img, (cx, y0), (cx, y1), self.c["grid"], 1)
            cv2.putText(img, str(mm), (cx + 2, y0 + 10), cv2.FONT_HERSHEY_SIMPLEX, 0.35, self.c["label"], 1, cv2.LINE_AA)
        for mm in range(0, int(bh) + 1, 100):
            _, cy = self._ipx(0, mm)
            cv2.line(img, (x0, cy), (x1, cy), self.c["grid"], 1)
            if mm:
                cv2.putText(img, str(mm), (x0 + 2, cy - 2), cv2.FONT_HERSHEY_SIMPLEX, 0.35, self.c["label"], 1, cv2.LINE_AA)
        cv2.rectangle(img, (x0, y0), (x1, y1), self.c["border"], 1)
        if wd.get("paper"):
            px, py, pw, ph = wd["paper"]
            a, b = self._ipx(px, py), self._ipx(px + pw, py + ph)
            cv2.rectangle(img, a, b, PAPER, -1)
            cv2.rectangle(img, a, b, self.c["paper_edge"], 1)
        if show_src and self.src is not None and self.prog is not None:
            gray, tr = self.src
            sw, sh = max(1, int(tr["w_px"] * tr["s"] * self.sc)), max(1, int(tr["h_px"] * tr["s"] * self.sc))
            sx, sy = self._ipx(self.origin[0] + tr["ox"], self.origin[1] + tr["oy"])
            g = cv2.cvtColor(cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_GRAY2BGR)
            g = (255 - (255 - g.astype(np.float32)) * 0.35).astype(np.uint8)
            ya, yb, xa, xb = max(sy, 0), min(sy + sh, h), max(sx, 0), min(sx + sw, w)
            if ya < yb and xa < xb:
                img[ya:yb, xa:xb] = g[ya - sy:yb - sy, xa - sx:xb - sx]
        if self.prog is not None:                       # the drawing area itself
            a = self._ipx(*self.origin)
            b = self._ipx(self.origin[0] + self.prog.W, self.origin[1] + self.prog.H)
            cv2.rectangle(img, a, b, self.c["area"], 1, cv2.LINE_AA)
        if wd.get("motors"):
            for mx, my in wd["motors"]:
                cv2.circle(img, self._ipx(mx, my), 4, self.c["motor"], -1, cv2.LINE_AA)
        return img

    def base(self, show_remaining, show_src):
        key = (show_remaining, show_src)
        if key not in self._base:
            img = self._paper(show_src)
            if show_remaining and self.px:
                cv2.polylines(img, self.px, False, GHOST, 1, cv2.LINE_AA, 4)
            self._base[key] = img
        return self._base[key]

    def render(self, t, show_travel=True, show_remaining=True, show_src=False, live=False, pen_xy=None):
        prog = self.prog
        if prog is None:
            img = self.base(False, False).copy()
        else:
            img = self.base(show_remaining, show_src).copy()
            i, pos, pen = prog.locate(t)
            k = int(np.searchsorted(prog.stroke_end, i, "left"))    # strokes fully drawn
            kt = int(np.searchsorted(prog.g0_line, i, "left"))      # travel moves fully done
            ink = LIVE_INK if live else INK
            if show_travel and kt:
                cv2.polylines(img, self.tpx[:kt], False, TRAVEL, 1, cv2.LINE_AA, 4)
            if k:
                cv2.polylines(img, self.px[:k], False, ink, self.thick, cv2.LINE_AA, 4)
            if i < len(prog.ops):
                cur = self._px(pos).reshape(1, 2)
                if prog.kind[i] == 2:
                    s, j = prog.stroke[i], prog.pt[i]
                    part = np.vstack([self.px[s][:j], cur])
                    cv2.polylines(img, [part], False, ink, self.thick, cv2.LINE_AA, 4)
                elif prog.kind[i] == 1 and show_travel:
                    prev = prog.end_xy[i - 1] if i > 0 else np.zeros(2)
                    cv2.polylines(img, [np.vstack([self._px(prev).reshape(1, 2), cur])], False,
                                  TRAVEL, 1, cv2.LINE_AA, 4)
            c = self._ipx(*(pos + self.origin))
            if pen:
                cv2.circle(img, c, 5, MARK, -1, cv2.LINE_AA)
            else:
                cv2.circle(img, c, 6, MARK, 2, cv2.LINE_AA)
            cv2.drawMarker(img, c, MARK, cv2.MARKER_CROSS, 16, 1, cv2.LINE_AA)
        if pen_xy is not None:                           # where the machine reports the pen is
            c = self._ipx(pen_xy[0], pen_xy[1])
            cv2.circle(img, c, 7, PEN_NOW, 2, cv2.LINE_AA)
            cv2.circle(img, c, 2, PEN_NOW, -1, cv2.LINE_AA)
        return img


def fmt_time(sec):
    sec = int(round(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
