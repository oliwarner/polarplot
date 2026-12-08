#!/usr/bin/env python3
"""Draw the figures for docs/geometry.md (standard library only):  python3 docs/figures.py

They use the same formulas as the firmware (firmware/agent.py, class World) and its default geometry,
so they stay true to the code. Output: docs/images/geometry-*.svg
"""
from math import atan2, cos, hypot, sin, sqrt
from pathlib import Path

OUT = Path(__file__).parent / "images"
A, B = (21.5, 32.0), (578.5, 32.0)          # agent.py MOTOR_A, MOTOR_B (board mm)
BOARD_W = 600.0
MIN_T, MAX_T = 0.2, 5.0                     # agent.py MIN_TENSION, MAX_TENSION

BLUE, ORANGE = "#257de0", "#f47230"         # belt A, belt B
INK, INK2, GRID, SAFE = "#1f2328", "#59636e", "#d0d7de", "#cce3fd"
FONT = "font-family='system-ui,-apple-system,Segoe UI,Helvetica,Arial,sans-serif'"


# ---------------------------------------------------------------- the maths (as in agent.py)
def lengths(x, y):
    return hypot(x - A[0], y - A[1]), hypot(x - B[0], y - B[1])


def xy(la, lb):
    d = hypot(B[0] - A[0], B[1] - A[1])
    ux, uy = (B[0] - A[0]) / d, (B[1] - A[1]) / d
    t = (la * la - lb * lb + d * d) / (2 * d)
    h = sqrt(max(la * la - t * t, 0.0))
    return A[0] + t * ux - h * uy, A[1] + t * uy + h * ux


def tensions(x, y):
    la, lb = lengths(x, y)
    uax, uay = (A[0] - x) / la, (A[1] - y) / la
    ubx, uby = (B[0] - x) / lb, (B[1] - y) / lb
    det = uax * uby - ubx * uay
    if abs(det) < 1e-6:                         # belts in line: no answer (the firmware returns 0, 0)
        return 0.0, 0.0
    return ubx / det, -uax / det


def safe(x, y):
    ta, tb = tensions(x, y)
    return min(ta, tb) >= MIN_T and max(ta, tb) <= MAX_T


# ---------------------------------------------------------------- SVG helpers
def svg(w, h, body, title):
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {w} {h}' width='{w}' height='{h}' {FONT} "
            f"role='img' aria-label='{title}'>\n<title>{title}</title>\n"
            f"<defs><marker id='arr' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7' markerHeight='7' "
            f"orient='auto-start-reverse'><path d='M0,0 L10,5 L0,10 z' fill='context-stroke'/></marker></defs>\n"
            f"<rect width='{w}' height='{h}' rx='10' fill='#ffffff'/>\n{body}</svg>\n")


def line(p, q, color, w=2, dash=None, arrow=False):
    d = f" stroke-dasharray='{dash}'" if dash else ""
    m = " marker-end='url(#arr)'" if arrow else ""
    return (f"<line x1='{p[0]:.1f}' y1='{p[1]:.1f}' x2='{q[0]:.1f}' y2='{q[1]:.1f}' stroke='{color}' "
            f"stroke-width='{w}' stroke-linecap='round'{d}{m}/>\n")


def text(p, s, size=14, color=INK, anchor="middle", weight="normal", italic=False):
    st = " font-style='italic'" if italic else ""
    return (f"<text x='{p[0]:.1f}' y='{p[1]:.1f}' font-size='{size}' fill='{color}' text-anchor='{anchor}' "
            f"font-weight='{weight}'{st}>{s}</text>\n")


def dot(p, color, r=5):
    return f"<circle cx='{p[0]:.1f}' cy='{p[1]:.1f}' r='{r}' fill='{color}' stroke='#ffffff' stroke-width='2'/>\n"


def poly(pts, color, w=2, dash=None, fill="none", close=False):
    d = f" stroke-dasharray='{dash}'" if dash else ""
    tag = "polygon" if close else "polyline"
    ps = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f"<{tag} points='{ps}' fill='{fill}' stroke='{color}' stroke-width='{w}' stroke-linejoin='round'{d}/>\n"


def motor(p, name):
    return (f"<rect x='{p[0] - 11:.1f}' y='{p[1] - 11:.1f}' width='22' height='22' rx='4' fill='{INK}'/>\n"
            + text((p[0], p[1] - 18), f"motor {name}", 13, INK, weight="600"))


# ---------------------------------------------------------------- figure 1: lengths and the triangle
def fig_geometry():
    s, ox, oy = 1.0, 60, 50
    T = lambda p: (ox + p[0] * s, oy + p[1] * s)
    P = (230.0, 400.0)
    la, lb = lengths(*P)
    d = hypot(B[0] - A[0], B[1] - A[1])
    t = (la * la - lb * lb + d * d) / (2 * d)
    F = (A[0] + t, A[1])
    b = ""
    b += f"<rect x='{ox}' y='{oy}' width='{BOARD_W * s}' height='450' fill='#f6f8fa' stroke='{GRID}'/>\n"
    b += line(T((0, 0)), T((70, 0)), INK2, 1.5, arrow=True) + text(T((78, 4)), "x", 13, INK2, "start", italic=True)
    b += line(T((0, 0)), T((0, 70)), INK2, 1.5, arrow=True) + text(T((-10, 86)), "y", 13, INK2, italic=True)
    b += text(T((4, -8)), "board (0, 0)", 12, INK2, "start")
    # the span d, the foot F, t and h
    b += line(T(A), T(B), INK2, 1.5, "5 5")
    b += text(T(((F[0] + B[0]) / 2, A[1] - 8)), "<tspan font-style='italic'>d</tspan> (motor spacing)", 13, INK2)
    b += line(T(A), T(F), INK, 3)
    b += text(T(((A[0] + F[0]) / 2 + 20, A[1] + 20)), "t", 15, INK, italic=True, weight="600")
    b += line(T(F), T(P), INK, 1.5, "4 4")
    b += text(T((F[0] + 12, (F[1] + P[1]) / 2)), "h", 15, INK, "start", italic=True, weight="600")
    fx, fy = T(F)
    b += f"<path d='M{fx + 12},{fy} v12 h-12' fill='none' stroke='{INK}' stroke-width='1.2'/>\n"
    b += text((fx - 4, fy + 30), "F", 13, INK, "end", italic=True)
    # the belts
    b += line(T(A), T(P), BLUE, 3) + line(T(B), T(P), ORANGE, 3)
    ma = T(((A[0] + P[0]) / 2, (A[1] + P[1]) / 2))
    mb = T(((B[0] + P[0]) / 2, (B[1] + P[1]) / 2))
    b += text((ma[0] - 14, ma[1] + 4), "L<tspan baseline-shift='sub' font-size='10'>A</tspan>  belt A", 15, INK, "end", weight="600")
    b += text((mb[0] + 14, mb[1] + 4), "belt B  L<tspan baseline-shift='sub' font-size='10'>B</tspan>", 15, INK, "start", weight="600")
    b += motor(T(A), "A") + motor(T(B), "B")
    b += dot(T(P), INK, 7) + text((T(P)[0], T(P)[1] + 26), "pen  (<tspan font-style='italic'>x</tspan>, <tspan font-style='italic'>y</tspan>)", 14, INK, weight="600")
    b += text((ox + BOARD_W * s - 8, oy + 440), "y points down, in mm, like the firmware", 12, INK2, "end")
    return svg(720, 530, b, "The pen hangs where two belts of length L_A and L_B meet")


# ---------------------------------------------------------------- figure 2: straight lines in belt space
def fig_belt_space():
    corners = [(170.0, 260.0), (430.0, 260.0), (430.0, 520.0), (170.0, 520.0)]
    edges = list(zip(corners, corners[1:] + corners[:1]))
    N = 60

    def board_edge(p, q):
        return [(p[0] + (q[0] - p[0]) * i / N, p[1] + (q[1] - p[1]) * i / N) for i in range(N + 1)]

    def naive_edge(p, q):                      # belt lengths changed linearly from corner to corner
        (pa, pb), (qa, qb) = lengths(*p), lengths(*q)
        return [xy(pa + (qa - pa) * i / N, pb + (qb - pb) * i / N) for i in range(N + 1)]

    want_b = [pt for p, q in edges for pt in board_edge(p, q)]
    naive_b = [pt for p, q in edges for pt in naive_edge(p, q)]
    want_l = [lengths(*pt) for pt in want_b]
    naive_l = [lengths(*pt) for pt in naive_b]

    # left panel: the board, 0..600 x 0..600 mm at 0.55
    s, ox, oy = 0.55, 40, 70
    TB = lambda p: (ox + p[0] * s, oy + p[1] * s)
    b = text((ox, 30), "On the board", 15, INK, "start", "600")
    b += text((ox, 50), "board mm", 12, INK2, "start")
    b += f"<rect x='{ox}' y='{oy}' width='{600 * s}' height='{600 * s}' fill='#f6f8fa' stroke='{GRID}'/>\n"
    b += poly([TB(p) for p in naive_b], ORANGE, 2, "6 5")
    b += poly([TB(p) for p in want_b], BLUE, 2.5)
    for i, c in enumerate(corners, 1):
        b += dot(TB(c), INK, 4.5)
    b += motor(TB(A), "A") + motor(TB(B), "B")
    for i, c in enumerate(corners, 1):
        dx = -12 if c[0] < 300 else 12
        dy = -8 if c[1] < 400 else 18
        b += text((TB(c)[0] + dx, TB(c)[1] + dy), str(i), 13, INK, "end" if dx < 0 else "start", "600")

    # right panel: belt lengths
    la_s = [p[0] for p in want_l + naive_l]
    lb_s = [p[1] for p in want_l + naive_l]
    lo = min(min(la_s), min(lb_s)) - 20
    hi = max(max(la_s), max(lb_s)) + 20
    lo, hi = 20 * int(lo // 20), 20 * int(hi // 20 + 1)
    side = 330
    k = side / (hi - lo)
    rx, ry = 470, 70
    TL = lambda p: (rx + (p[0] - lo) * k, ry + side - (p[1] - lo) * k)
    b += text((rx, 30), "In belt lengths", 15, INK, "start", "600")
    b += text((rx, 50), "what the motors actually control", 12, INK2, "start")
    for v in range(lo, hi + 1, 100 if hi - lo > 400 else 50):
        p, q = TL((v, lo)), TL((v, hi))
        b += line(p, q, GRID, 1) + text((p[0], p[1] + 16), str(v), 11, INK2)
        p, q = TL((lo, v)), TL((hi, v))
        b += line(p, q, GRID, 1) + text((p[0] - 6, p[1] + 4), str(v), 11, INK2, "end")
    b += text((rx + side / 2, ry + side + 36), "L<tspan baseline-shift='sub' font-size='9'>A</tspan>  belt A length (mm)", 12, INK2)
    yl = (rx - 40, ry + side / 2)
    b += (f"<text transform='translate({yl[0]},{yl[1]}) rotate(-90)' font-size='12' fill='{INK2}' "
          f"text-anchor='middle'>L<tspan baseline-shift='sub' font-size='9'>B</tspan>  belt B length (mm)</text>\n")
    b += poly([TL(p) for p in naive_l], ORANGE, 2, "6 5")
    b += poly([TL(p) for p in want_l], BLUE, 2.5)
    for i, c in enumerate(corners, 1):
        p = TL(lengths(*c))
        b += dot(p, INK, 4.5)
        b += text((p[0] + 9, p[1] - 7), str(i), 13, INK, "start", "600")

    # legend
    ly = 452
    b += line((40, ly), (72, ly), BLUE, 2.5) + text((80, ly + 5), "a straight line on the board: what we want", 13, INK, "start")
    b += line((40, ly + 24), (72, ly + 24), ORANGE, 2, "6 5")
    b += text((80, ly + 29), "both belts changed at steady rates: what a naive plotter draws", 13, INK, "start")
    return svg(840, 500, b, "A square on the board is curved in belt lengths, and straight belt moves draw curves")


# ---------------------------------------------------------------- figure 3: tension and the safe area
def fig_tension():
    s, ox, oy = 0.55, 40, 50
    H = 1000.0
    T = lambda p: (ox + p[0] * s, oy + p[1] * s)
    # the safe area, traced column by column (it's one run of y in each column)
    top, bot = [], []
    for xi in range(0, 601, 4):
        x = float(xi)
        ys = [y for y in range(2, int(H) + 1, 2) if safe(x, float(y))]
        if ys:
            top.append((x, ys[0]))
            bot.append((x, ys[-1]))
    region = top + bot[::-1]
    b = f"<rect x='{ox}' y='{oy}' width='{600 * s}' height='{H * s}' fill='#f6f8fa' stroke='{GRID}'/>\n"
    b += poly([T(p) for p in region], "#84b9f3", 1.5, fill=SAFE, close=True)
    b += text(T((300, 760)), "safe area", 15, "#0f4a96", weight="600")
    b += text(T((300, 785)), "both belts between 0.2× and 5×", 12, "#0f4a96")
    b += text(T((300, 803)), "the gondola's weight", 12, "#0f4a96")
    b += motor(T(A), "A") + motor(T(B), "B")

    # forces at one point, drawn to scale (in gondola weights)
    P = (200.0, 380.0)
    ta, tb = tensions(*P)
    la, lb = lengths(*P)
    W = 80                                  # px per gondola weight
    ua = ((A[0] - P[0]) / la, (A[1] - P[1]) / la)
    ub = ((B[0] - P[0]) / lb, (B[1] - P[1]) / lb)
    p = T(P)
    b += line(T(A), p, BLUE, 1.2, "3 4") + line(T(B), p, ORANGE, 1.2, "3 4")
    qa = (p[0] + ua[0] * ta * W, p[1] + ua[1] * ta * W)
    qb = (p[0] + ub[0] * tb * W, p[1] + ub[1] * tb * W)
    qw = (p[0], p[1] + W)
    b += line(p, qa, BLUE, 3, arrow=True) + line(p, qb, ORANGE, 3, arrow=True) + line(p, qw, INK, 3, arrow=True)
    b += text((qa[0] - 4, qa[1] - 8), f"T<tspan baseline-shift='sub' font-size='9'>A</tspan> = {ta:.2f}", 13, INK, "end", "600")
    b += text((qb[0] + 4, qb[1] - 8), f"T<tspan baseline-shift='sub' font-size='9'>B</tspan> = {tb:.2f}", 13, INK, "start", "600")
    b += text((qw[0] + 8, qw[1] + 4), "weight = 1", 13, INK, "start", "600")
    b += dot(p, INK, 5)

    # side note
    nx = ox + 600 * s + 30
    notes = ["Forces on the gondola, drawn to", "scale at one point. The two belt", "pulls and the weight must add", "up to nothing, which fixes both", "tensions.", "",
             "Where either tension leaves", "0.2–5× the weight, the firmware", "refuses to go (grey):", "",
             "• along the top, the belts are", "   nearly in line and pull against", "   each other: tension soars;", "",
             "• low down at the sides, one", "   belt goes slack and the pen", "   swings.", "",
             "Motors as in agent.py's defaults:", f"A ({A[0]:g}, {A[1]:g}), B ({B[0]:g}, {B[1]:g})."]
    for i, n in enumerate(notes):
        b += text((nx, oy + 30 + i * 19), n, 13, INK2 if n.startswith(("Motors", "A (")) else INK, "start")
    return svg(int(nx + 250), int(oy + H * s + 30), b, "The safe area, where both belt tensions stay usable, and the forces at one point")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, f in (("geometry-belts", fig_geometry), ("geometry-belt-space", fig_belt_space),
                    ("geometry-tension", fig_tension)):
        (OUT / f"{name}.svg").write_text(f())
        print("wrote", OUT / f"{name}.svg")
