"""A pen test card: one sheet (A5 landscape) that tries a pen at different speeds, landings,
heavinesses and ways of laying lines, labelled, so its preset can be set from what's on the paper.

    Speed      the same wave at six speeds          -> its speed (and how much it bleeds)
    Landing    taps held down 0 to 2 s              -> the blot it leaves where it lands
    Heaviness  patches A-F, light to lines touching -> the gap it needs between lines
    Laying     back and forth / one way / crossed / alternate rows
                                                    -> one way, crossing, drying time

legend() says what each mark on the card is; card() makes the G-code.
"""
import math

import numpy as np

from hub import drawing
from hub.config import gcode_f, pen_line_width

W, H = 210.0, 148.0
SPEEDS = [10, 15, 25, 35, 50, 75]                  # mm/s (cards printed before 2026-12 say mm/min: 600 to 4500)
DWELLS = [0, 200, 500, 1000, 2000]                 # ms held down
HEAVY = [4.0, 3.0, 2.2, 1.6, 1.25, 1.0]            # row spacing, in line widths (1.0: lines touch)
LAYING = [("both", "back and forth"), ("oneway", "one way"), ("crossed", "crossed"), ("alternate", "alternate rows")]  # a b c d


def line_of(profile, speeds):
    speed = float(profile.get("speed") or speeds.get("draw", 30.0))
    return pen_line_width(float(profile.get("width") or 0.4), float(profile.get("bleed") or 0), speed), speed


def legend(profile, speeds):
    """What the card tests, with the values each mark stands for (speeds in mm/s)."""
    lw, speed = line_of(profile, speeds)
    return {"line": round(lw, 2), "speed": round(speed, 2), "speeds": SPEEDS, "dwells": DWELLS,
            "heaviness": [{"mark": chr(65 + i), "spacing": round(k * lw, 2), "gap": round(max(0.0, (k - 1) * lw), 2)}
                          for i, k in enumerate(HEAVY)],
            "laying": [{"key": k, "label": t, "mark": "abcd"[i]} for i, (k, t) in enumerate(LAYING)]}


class _G:
    """A little G-code writer that keeps the pen state."""

    def __init__(self, travel):                                  # mm/s
        self.out, self.down, self.travel = ["G90", "M5"], False, gcode_f(travel)

    def up(self):
        if self.down:
            self.out.append("M5")
            self.down = False

    def go(self, x, y):
        self.up()
        self.out.append(f"G0 X{x:.2f} Y{y:.2f} F{self.travel}")

    def draw(self, pts, speed):                                  # mm/s
        pts = np.asarray(pts, float)
        if len(pts) < 2:
            return
        self.go(*pts[0])
        self.out.append("M3")
        self.down = True
        for x, y in pts[1:]:
            self.out.append(f"G1 X{x:.2f} Y{y:.2f} F{gcode_f(speed)}")
        self.up()

    def tap(self, x, y, ms, speed):
        self.go(x, y)
        self.out.append("M3")
        self.down = True
        if ms:
            self.out.append(f"G4 P{int(ms)}")
        self.out.append(f"G1 X{x + 0.05:.2f} Y{y:.2f} F{gcode_f(speed)}")
        self.up()

    def text(self, s, x, y, size=2.6, align="left"):
        for p in drawing.text_geometry({"type": "text", "x": x, "y": y, "text": s, "size": size, "font": "sans", "align": align})[0]:
            self.draw(p, 30.0)                            # labels: at 30 mm/s


def _rows(x0, y0, w, h, spacing, vertical=False):
    """Row lines across a rectangle, in order, each left-to-right (or top-to-bottom)."""
    out = []
    n = max(1, int(h / spacing)) if not vertical else max(1, int(w / spacing))
    for i in range(n + 1):
        if vertical:
            x = x0 + i * spacing
            if x > x0 + w:
                break
            out.append([(x, y0), (x, y0 + h)])
        else:
            y = y0 + i * spacing
            if y > y0 + h:
                break
            out.append([(x0, y), (x0 + w, y)])
    return out


def card(label, profile, speeds):
    """-> (G-code text, legend). Only short labels go on the card, sized for the pen (a fat pen can't
    write small) and spaced for it; how to read it is in the pen editor."""
    lg = legend(profile, speeds)
    lw = lg["line"]
    ts0 = min(5.0, max(2.4, 3.2 * lw))                  # label height
    # a fat pen needs bigger labels and more room: shrink the labels and patches until it fits the card
    for k in (1.0, 0.9, 0.8, 0.7, 0.6):
        for ph3 in (14.0, 11.0, 8.0):
            g, end = _layout(label, lg, max(2.4, ts0 * k), ph3, float(speeds.get("travel", 60.0)))
            if end <= H - 4:
                return "\n".join(g.out), lg
    return "\n".join(g.out), lg


def _layout(label, lg, ts, ph3, travel):
    """Draw the card with labels ts mm high and heaviness patches ph3 mm tall -> (writer, bottom y)."""
    lw, speed = lg["line"], lg["speed"]
    pad = max(1.5, lw)                                  # clear paper between things (a fat line needs more)
    clear = lw + pad                                    # from one drawn edge to the next: half a line each side
    drop = 0.35 * ts                                    # how far letters like p and g hang below the line
    g = _G(travel)
    y = 8 + ts * 1.3
    g.text(label, 10, y, ts * 1.3)
    y += 0.35 * ts * 1.3 + clear

    def heading(n, s, y):
        g.text(f"{n} {s}", 10, y + ts, ts)
        return y + ts + drop + clear

    # 1. speed: the same wave at each speed
    y = heading(1, "speed", y)
    for i, sp in enumerate(SPEEDS):
        x0 = 10 + i * 32
        t = np.linspace(0, 1, 60)
        g.draw(np.column_stack([x0 + 26 * t, y + 3.5 - 3.5 * np.sin(t * 2 * math.pi * 1.5)]), sp)
        g.text(str(sp), x0 + 13, y + 7 + clear + ts, ts, "centre")
    y += 7 + clear + ts + drop + clear

    # 2. landing: taps held down for a while
    y = heading(2, "landing", y)
    for i, ms in enumerate(DWELLS):
        x = 16 + i * 26
        g.tap(x, y + lw, ms, speed)
        g.text(f"{ms / 1000:g}", x, y + 2 * lw + clear + ts, ts, "centre")
    y += 2 * lw + clear + ts + drop + clear

    # 3. heaviness: from light hatching to lines touching
    y = heading(3, "heaviness", y)
    ph = ph3
    for i, hv in enumerate(lg["heaviness"]):
        x0 = 10 + i * 32
        for r in _rows(x0, y, 26, ph, hv["spacing"]):
            g.draw(r, speed)                                      # one way, in order: only the spacing changes
        g.text(hv["mark"], x0 + 13, y + ph + clear + ts, ts, "centre")
    y += ph + clear + ts + drop + clear

    # 4. laying: the same density laid four ways
    y = heading(4, "laying", y)
    sp = round(1.5 * lw, 2)
    ph = max(6.0, min(20.0, H - 6 - clear - ts - drop - y))
    for i, (key, name) in enumerate(LAYING):
        x0, w = 10 + i * 48, 40
        rows = _rows(x0, y, w, ph, sp)
        if key == "both":                                        # one continuous back-and-forth stroke
            pts = []
            for j, (a, b) in enumerate(rows):
                pts += [a, b] if j % 2 == 0 else [b, a]
            g.draw(pts, speed)
        elif key == "oneway":
            for r in rows:
                g.draw(r, speed)
        elif key == "crossed":
            for r in rows + _rows(x0, y, w, ph, sp, vertical=True):
                g.draw(r, speed)
        else:                                                    # alternate rows first, then the ones between
            for r in rows[0::2] + rows[1::2]:
                g.draw(r, speed)
        g.text("abcd"[i], x0 + w / 2, y + ph + clear + ts, ts, "centre")
    g.go(0, 0)
    return g, y + ph + clear + ts + drop + lw / 2
