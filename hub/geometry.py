"""Where a job lands on the board, and whether the plotter can draw it there."""
import math
import re

import cv2
import numpy as np

import plotmodel as pm


def origin(paper, job_offset):
    """Board position of the drawing's (0, 0): the job's paper top-left + its offset on that paper."""
    return paper["x"] + job_offset["x"], paper["y"] + job_offset["y"]


def lift(x, y, motors, dz):
    """Where to send the firmware so the pen lands on (x, y) of a surface `dz` mm in front of the
    board (a box canvas). The firmware works in the board's plane: it sets each belt to the flat
    distance to its target. Out at dz the belt also has to reach forwards, so it needs
    sqrt(flat^2 + dz^2): find the point on the board whose flat distances are exactly those."""
    if not dz:
        return x, y
    (ax, ay), (bx, by) = motors
    la = math.hypot(x - ax, y - ay) ** 2 + dz * dz
    lb = math.hypot(x - bx, y - by) ** 2 + dz * dz
    d = math.hypot(bx - ax, by - ay)
    a = (la - lb + d * d) / (2 * d)
    h = math.sqrt(max(la - a * a, 0.0))
    ux, uy = (bx - ax) / d, (by - ay) / d
    px, py = ax + a * ux, ay + a * uy
    c1 = (px - h * uy, py + h * ux)                  # the two crossings of the belt circles:
    c2 = (px + h * uy, py - h * ux)                  # the pen hangs below the motors (larger y)
    return c1 if c1[1] > c2[1] else c2


_MOVE = re.compile(r"^(G[01]) X(-?[\d.]+) Y(-?[\d.]+)(.*)$")


def lift_line(line, ox, oy, motors, dz):
    """A normalised G-code line (drawing coordinates, origin ox, oy on the board) for a surface dz
    in front of the board. Lines that aren't moves pass through."""
    if not dz:
        return line
    m = _MOVE.match(line)
    if not m:
        return line
    x, y = lift(float(m.group(2)) + ox, float(m.group(3)) + oy, motors, dz)
    return f"{m.group(1)} X{x - ox:.2f} Y{y - oy:.2f}{m.group(4)}"


def pen_overlaps(program, pens, res=2.0, min_mm2=1.0):
    """Where pens' ink lands on other pens' ink, in drawing order -> [(earlier, later, mm2)] (pen
    indices). Each pen's strokes are drawn at its real line width on a raster (res px/mm)."""
    if not program.strokes:
        return []
    b = program.bbox()
    w, h = int((b[2] - b[0]) * res) + 8, int((b[3] - b[1]) * res) + 8
    if w * h > 12e6:                                     # a huge drawing: coarser is fine for this
        res *= math.sqrt(12e6 / (w * h))
        w, h = int((b[2] - b[0]) * res) + 8, int((b[3] - b[1]) * res) + 8
    masks, order = {}, []
    for _, _, p, tool in program.strokes:
        if tool not in masks:
            masks[tool] = np.zeros((h, w), np.uint8)
            order.append(tool)
        pen = pens[tool] if 0 <= tool < len(pens) else {}
        th = max(1, int(round(float(pen.get("line") or pen.get("width") or 0.5) * res)))
        pts = np.round((np.array(p).reshape(-1, 2) - (b[0], b[1])) * res * 16 + 4 * 16).astype(np.int32)
        cv2.polylines(masks[tool], [pts.reshape(-1, 1, 2)], False, 1, th, cv2.LINE_8, 4)
    out = []
    for i, a in enumerate(order):
        for c in order[i + 1:]:
            mm2 = float(np.count_nonzero(masks[a] & masks[c])) / (res * res)
            if mm2 >= min_mm2:
                out.append((a, c, round(mm2, 1)))
    return out


def problems(settings, motors, paper, job_offset, program):
    """Reasons the program can't be drawn with this paper and placement (empty list = fine)."""
    ox, oy = origin(paper, job_offset)
    pts = np.array(program.all_points() or [(0.0, 0.0)], float) + (ox, oy)
    pts = np.vstack([pts, [[ox, oy]]])                # the hub travels to the origin first
    out = []
    bw, bh = settings["board"]["w"], settings["board"]["h"]
    off = np.count_nonzero((pts[:, 0] < 0) | (pts[:, 0] > bw) | (pts[:, 1] < 0) | (pts[:, 1] > bh))
    if off:
        out.append(f"{off} point(s) are off the board")
    bad = np.count_nonzero(~pm.safe_array(motors, pts[:, 0], pts[:, 1]))
    if bad:
        out.append(f"{bad} point(s) are where a cord would go slack (the shaded area)")
    b = program.bbox()
    if b[2] > b[0] and (job_offset["x"] + b[0] < -0.5 or job_offset["y"] + b[1] < -0.5 or
                        job_offset["x"] + b[2] > paper["w"] + 0.5 or job_offset["y"] + b[3] > paper["h"] + 0.5):
        out.append("the drawing goes past the edge of the paper")
    return out


def thumbnail(program, size=240, pens=None):
    """PNG bytes: the drawing in its pens' colours on white, longest side `size` px."""
    b = program.bbox()
    w, h = max(b[2] - b[0], 1.0), max(b[3] - b[1], 1.0)
    s = (size - 8) / max(w, h)
    W, H = int(w * s) + 8, int(h * s) + 8
    img = np.full((H, W, 3), 255, np.uint8)
    pens = pens or [{"color": "#282828"}]
    by_pen = {}
    for _, _, p, pen in program.strokes:
        by_pen.setdefault(pen, []).append(np.round((np.array(p).reshape(-1, 2) - (b[0], b[1])) * s * 16 + 4 * 16).astype(np.int32))
    for pen, polys in sorted(by_pen.items()):
        h = pens[pen % len(pens)]["color"].lstrip("#")
        colour = (int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16))
        cv2.polylines(img, polys, False, colour, 1, cv2.LINE_AA, 4)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()
