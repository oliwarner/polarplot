"""G-code normaliser and model.

Any G-code (from img2gcode, Inkscape, vpype, by hand...) is rewritten into the small dialect the
plotter firmware speaks: absolute mm, `G0 X Y`, `G1 X Y F`, `M3` (pen down), `M5` (pen up),
`G4 P<ms>`, and `M6 T<n>` (change to pen n: the hub stops there and asks for it; the firmware
never sees it). Arcs are flattened, Z moves become pen up/down, comments and unsupported words go.
The model then knows, for every output line, where the pen is afterwards, whether it is down and
when the line finishes - that drives the preview, the progress display and resume-from-line.
"""
import math
import re

RAPID_MM_S = 60.0          # the firmware's G0 speed
MAX_MM_S = 150.0           # the firmware's speed cap (agent.py MAX_SPEED_MM_S)
PEN_S = 0.26               # pen servo time per M3/M5 (eased: ~0.25 s down, ~0.15 s up, plus settling)
ARC_SEG_MM = 0.8           # arcs are cut into chords about this long

_WORD = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
# the hub's own drawing lines, exactly as img2gcode.op_text writes them: most of every job, so they
# skip the general parser (a One line drawing is 150,000 of them)
_OWN_G1 = re.compile(r"G1 X(-?\d+\.\d+) Y(-?\d+\.\d+) F(\d+)$")


def _strip_comments(line):
    out, depth = [], 0
    for ch in line:
        if ch == ";" and depth == 0:
            break
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


class Program:
    """Normalised G-code plus a timeline. Arrays are indexed by output line."""

    def __init__(self):
        self.lines = []        # normalised G-code
        self.end_t = []        # time (s) at which each line has finished
        self.x, self.y = [], []   # pen position after each line (drawing mm)
        self.pen = []          # pen down after each line
        self.strokes = []      # [[t0, t1, [x0, y0, x1, y1, ...], pen], ...] pen-down polylines
        self.changes = []      # [[line, pen], ...]: an M6 pen change at that output line
        self.travels = []      # [[t0, t1, x0, y0, x1, y1], ...] pen-up moves
        self.draw_len = 0.0
        self.travel_len = 0.0
        self.total = 0.0
        self.warnings = []

    # bounding boxes ---------------------------------------------------------
    def bbox(self, drawn_only=True):
        xs, ys = [], []
        for _, _, p, _ in self.strokes:
            xs += p[0::2]
            ys += p[1::2]
        if not drawn_only:
            for _, _, x0, y0, x1, y1 in self.travels:
                xs += [x0, x1]
                ys += [y0, y1]
        if not xs:
            return [0.0, 0.0, 0.0, 0.0]
        return [min(xs), min(ys), max(xs), max(ys)]

    def all_points(self):
        """Every position the pen visits (for the safe-area check)."""
        pts = []
        for _, _, p, _ in self.strokes:
            pts += list(zip(p[0::2], p[1::2]))
        for _, _, x0, y0, x1, y1 in self.travels:
            pts += [(x0, y0), (x1, y1)]
        return pts

    def state_before(self, i):
        """(x, y, pen_down) just before output line i."""
        if i <= 0:
            return 0.0, 0.0, False
        return self.x[i - 1], self.y[i - 1], self.pen[i - 1]

    def pens_used(self):
        """How many pens the program asks for (pens are numbered from 0)."""
        return 1 + max([c[1] for c in self.changes] + [0])

    def pen_at(self, i):
        """The pen in use at output line i. Before the first change, that first change's pen: it's
        the one to put in before starting."""
        cur = self.changes[0][1] if self.changes else 0
        for line, pen in self.changes:
            if line >= i:
                break
            cur = pen
        return cur

    def preview(self, pens=None):
        r = lambda v: round(v, 2)
        return {
            "total": round(self.total, 2), "lines": len(self.lines),
            "bbox": [r(v) for v in self.bbox()], "draw_len": round(self.draw_len), "travel_len": round(self.travel_len),
            "strokes": [[round(t0, 3), round(t1, 3), [r(v) for v in p], pen] for t0, t1, p, pen in self.strokes],
            "changes": [[line, pen, round(self.end_t[line], 2)] for line, pen in self.changes],
            "pens": pens or default_pens(self.pens_used()),
            "travels": [[round(t0, 3), round(t1, 3)] + [r(v) for v in m] for t0, t1, *m in self.travels],
            "line_t": [round(t, 2) for t in self.end_t],
        }


PEN_COLOURS = ["#232629", "#da4453", "#2980b9", "#27ae60", "#f67400", "#8e44ad", "#16a085", "#7f5c3a"]


def default_pens(n):
    """Pens for G-code that asks for n of them but doesn't say what they are."""
    return [{"color": PEN_COLOURS[i % len(PEN_COLOURS)], "width": 0.5, "name": ""} for i in range(max(1, n))]


def job_pens(job, program):
    """A job's pens, one for every pen its program asks for."""
    pens = list(job.get("pens") or [])
    need = program.pens_used()
    return pens + default_pens(need)[len(pens):need] if len(pens) < need else pens


def pen_label(pens, i):
    """'pen 2 (red marker, 2 mm)' - for messages."""
    from .config import PEN_TYPES
    p = pens[i] if 0 <= i < len(pens) else {}
    kind = p.get("label") or PEN_TYPES.get(p.get("type") or "", {}).get("label")
    bits = [b for b in (p.get("name"), kind, f"{p['width']:g} mm" if p.get("width") else "") if b]
    return f"pen {i + 1}" + (f" ({', '.join(bits)})" if bits else "")


def normalise(text, flip_y=False, z_down_below=0.0):
    """G-code text -> Program. flip_y mirrors files whose Y axis points up (most CAM tools)."""
    raw = []                                  # (kind, x, y, feed_or_ms)
    warnings = []
    x = y = 0.0
    absolute, unit, feed = True, 1.0, 1800.0
    pen = False
    motion = 0
    tool = None                               # a T word waiting for its M6
    seen = set()

    def warn(msg):
        if msg not in seen:
            seen.add(msg)
            warnings.append(msg)

    for ln, line in enumerate(text.splitlines(), 1):
        own = _OWN_G1.match(line)
        if own:                               # what the general path below does with such a line
            motion = 1
            feed = float(own[3]) * unit
            nx, ny = float(own[1]) * unit, float(own[2]) * unit
            if not absolute:
                nx, ny = x + nx, y + ny
            raw.append(("G1", nx, ny, feed))
            x, y = nx, ny
            continue
        if ";" not in line and "(" not in line:
            words = [(l.upper(), float(v)) for l, v in _WORD.findall(line)]
        else:
            words = [(l.upper(), float(v)) for l, v in _WORD.findall(_strip_comments(line))]
        if not words:
            continue
        vals, gs, ms = {}, [], []
        for l, v in words:
            if l == "G":
                gs.append(v)
            elif l == "M":
                ms.append(int(v))
            elif l == "T":
                tool = int(v)
            elif l in vals:
                pass
            else:
                vals[l] = v
        new_motion = None
        dwell = None
        for g in gs:
            gi = int(round(g * 10))           # G0, G1, G2, G3, G4, G20, G21, G28, G90, G91, G92 ...
            if gi in (0, 10, 20, 30):
                new_motion = gi // 10
            elif gi == 40:
                dwell = vals.get("P", vals.get("S", 0) * 1000.0)
            elif gi == 200:
                unit = 25.4
            elif gi == 210:
                unit = 1.0
            elif gi == 900:
                absolute = True
            elif gi == 910:
                absolute = False
            elif gi == 920:
                warn("G92 (set position) is ignored: the hub places the drawing.")
            elif gi == 280:
                warn("G28 (home) is ignored.")
            elif gi in (170, 180, 190, 540, 940, 640, 610, 211):
                pass
            else:
                warn(f"G{g:g} is not supported and was ignored (line {ln}).")
        for m in ms:
            if m in (3, 4):
                if not pen:
                    raw.append(("M3",))
                pen = True
            elif m == 5:
                if pen:
                    raw.append(("M5",))
                pen = False
            elif m == 6:
                if pen:
                    raw.append(("M5",))
                    pen = False
                raw.append(("M6", max(0, tool if tool is not None else 0)))
            elif m in (0, 1, 2, 30, 7, 8, 9, 84, 17, 18, 106, 107):
                pass
            else:
                warn(f"M{m} is not supported and was ignored (line {ln}).")
        if "F" in vals and not (new_motion == 0 or (new_motion is None and motion == 0)):
            feed = vals["F"] * unit             # F on a travel move doesn't change the drawing speed
        if dwell is not None:
            raw.append(("G4", 0, 0, dwell))
        if new_motion is not None:
            motion = new_motion
        if "Z" in vals:                       # Z as pen: low = down
            down = vals["Z"] * unit <= z_down_below
            if down != pen:
                raw.append(("M3",) if down else ("M5",))
                pen = down
        if "X" not in vals and "Y" not in vals:
            continue
        nx = (vals["X"] * unit if absolute else x + vals["X"] * unit) if "X" in vals else x
        ny = (vals["Y"] * unit if absolute else y + vals["Y"] * unit) if "Y" in vals else y
        if motion in (2, 3):
            if "I" in vals or "J" in vals:
                cx, cy = x + vals.get("I", 0.0) * unit, y + vals.get("J", 0.0) * unit
                rad = math.hypot(x - cx, y - cy)
                a0, a1 = math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
                if motion == 2:               # clockwise: angle decreases
                    while a1 >= a0:
                        a1 -= 2 * math.pi
                else:
                    while a1 <= a0:
                        a1 += 2 * math.pi
                n = max(2, int(abs(a1 - a0) * rad / ARC_SEG_MM) + 1)
                for k in range(1, n + 1):
                    a = a0 + (a1 - a0) * k / n
                    px, py = (cx + rad * math.cos(a), cy + rad * math.sin(a)) if k < n else (nx, ny)
                    raw.append(("G1", px, py, feed))
            else:
                warn("Arcs given with R are drawn as straight lines.")
                raw.append(("G1", nx, ny, feed))
        else:
            if motion == 0:                   # travel: its own F if it has one, else the firmware's rapid
                raw.append(("G0", nx, ny, vals["F"] * unit if "F" in vals else None))
            else:
                raw.append(("G1", nx, ny, feed))
        x, y = nx, ny
    if pen:
        raw.append(("M5",))

    if flip_y:
        ys = [r[2] for r in raw if r[0] in ("G0", "G1")]
        top = max(ys) if ys else 0.0
        raw = [(r[0], r[1], top - r[2], r[3]) if r[0] in ("G0", "G1") else r for r in raw]

    return _build(raw, warnings)


def _build(raw, warnings):
    p = Program()
    p.warnings = warnings
    t, x, y, pen = 0.0, 0.0, 0.0, False
    stroke = None
    tool = next((r[1] for r in raw if r[0] == "M6"), 0)      # strokes before any M6 use the first pen
    for r in raw:
        kind = r[0]
        if kind in ("G0", "G1"):
            nx, ny, f = r[1], r[2], r[3]
            d = math.hypot(nx - x, ny - y)
            v = (RAPID_MM_S if not f else max(1.0, min(f / 60.0, MAX_MM_S))) if kind == "G0" \
                else max(1.0, min(f / 60.0, MAX_MM_S))
            t0, t = t, t + d / v
            if pen:
                if stroke is None:
                    stroke = [t0, t, [x, y], tool]
                stroke[2] += [nx, ny]
                stroke[1] = t
                p.draw_len += d
            elif d > 1e-6:
                p.travels.append([t0, t, x, y, nx, ny])
                p.travel_len += d
            x, y = nx, ny
            if kind == "G0":
                p.lines.append(f"G0 X{nx:.2f} Y{ny:.2f}" + (f" F{f:.0f}" if f else ""))
            else:
                p.lines.append(f"G1 X{nx:.2f} Y{ny:.2f} F{f:.0f}")
        elif kind in ("M3", "M5"):
            t += PEN_S
            down = kind == "M3"
            if pen and not down and stroke is not None:
                p.strokes.append(stroke)
                stroke = None
            pen = down
            p.lines.append(kind)
        elif kind == "G4":
            t += r[3] / 1000.0
            p.lines.append(f"G4 P{r[3]:.0f}")
        elif kind == "M6":
            if stroke is not None:
                p.strokes.append(stroke)
                stroke = None
            tool = r[1]
            p.changes.append([len(p.lines), tool])
            p.lines.append(f"M6 T{tool}")
        p.end_t.append(t)
        p.x.append(x)
        p.y.append(y)
        p.pen.append(pen)
    if stroke is not None:
        p.strokes.append(stroke)
    p.total = t
    return p


def clip_text(text, x, y, w, h):
    """A part of a program: only what it draws inside the box x, y, w, h (drawing mm), moved so the
    box's corner is 0, 0. The program as it stands is cut, not made again, so the part is exactly
    what the whole would draw there: the same lines, speeds, pens and order. Lines leaving the box
    lift the pen at its edge and land again where they come back in; pen changes are kept only for
    pens that draw something in it. Works on normalised G-code (absolute mm, G0/G1/M3/M5/M6/G4)."""
    out = ["G90", "M5"]
    px = py = 0.0                   # where the program's pen is (drawing mm)
    down = False                    # the program's pen
    o_down = False                  # the part's pen
    o_at = None                     # where the part's pen is (drawing mm), after its last move
    tool, o_tool = None, None       # the pen the program has in, the pen the part last asked for
    travel_f = None

    def num(s, k, default):
        m = re.search(k + r"(-?[\d.]+)", s)
        return float(m.group(1)) if m else default

    def clip(a, b):
        """Segment a -> b cut to the box -> (t0, t1) or None."""
        d0, d1 = b[0] - a[0], b[1] - a[1]
        t0, t1 = 0.0, 1.0
        for p, q in ((-d0, a[0] - x), (d0, x + w - a[0]), (-d1, a[1] - y), (d1, y + h - a[1])):
            if abs(p) < 1e-12:
                if q < 0:
                    return None
                continue
            r = q / p
            if p < 0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
        return (t0, t1) if t0 <= t1 else None

    def pt(v):
        return f"X{v[0] - x:.2f} Y{v[1] - y:.2f}"

    for line in text.splitlines():
        s = line.split(";")[0].strip().upper()
        if not s:
            continue
        if s.startswith("M6"):
            tool = int(num(s, "T", 0))
            continue
        if s.startswith("M3"):
            down = True
            continue
        if s.startswith("M5"):
            down = False
            if o_down:
                out.append("M5")
                o_down = False
            continue
        if s.startswith("G4"):
            if o_down:
                out.append(s)
            continue
        if s.startswith(("G0", "G1")):
            nx, ny = num(s, "X", px), num(s, "Y", py)
            f = num(s, "F", None)
            if s.startswith("G0"):
                travel_f = f or travel_f
            if down and not s.startswith("G0"):
                a, b = (px, py), (nx, ny)
                c = clip(a, b)
                if c and (c[1] > c[0] or (a == b)):
                    p0 = (a[0] + (b[0] - a[0]) * c[0], a[1] + (b[1] - a[1]) * c[0])
                    p1 = (a[0] + (b[0] - a[0]) * c[1], a[1] + (b[1] - a[1]) * c[1])
                    if not o_down or o_at is None or math.hypot(p0[0] - o_at[0], p0[1] - o_at[1]) > 1e-6:
                        if o_down:
                            out.append("M5")
                        if tool is not None and tool != o_tool:
                            out.append(f"M6 T{tool}")
                            o_tool = tool
                        out.append(f"G0 {pt(p0)}" + (f" F{travel_f:g}" if travel_f else ""))
                        out.append("M3")
                        o_down = True
                    if p1 != p0:
                        out.append(f"G1 {pt(p1)}" + (f" F{f:g}" if f else ""))
                    o_at = p1
                    if c[1] < 1.0 - 1e-9:            # it leaves the box here
                        out.append("M5")
                        o_down = False
                elif o_down:
                    out.append("M5")
                    o_down = False
            elif down and s.startswith("G0") and o_down:
                out.append("M5")                     # a pen-down jump: not drawn by us
                o_down = False
            px, py = nx, ny
            continue
        if s.startswith(("G90", "G21")):
            continue
        # anything else (settings, comments as commands) is left out: the part only draws
    if o_down:
        out.append("M5")
    out.append("G0 X0 Y0" + (f" F{travel_f:g}" if travel_f else ""))
    out.append("M5")
    return "\n".join(out)
