"""Drawings made on a blank page (or on top of a picture): lines, rectangles, ellipses, freehand lines
and text, turned into pen strokes.

Two kinds of font (hub/fonts; each font's credits and licence travel with it):
- single-stroke ("stroke"): the Hershey fonts and Evil Mad Scientist's EMS fonts, as SVG fonts. Every
  letter is drawn as the pen would write it, one line.
- outline: ordinary TrueType fonts (Google Fonts, OFL), for display, signwriting and script lettering.
  A letter is a closed shape, so it's drawn as its outline, filled in, hatched, or as a single line
  down the middle of each stroke (the handwriting tracer).

A drawing is a document: {"shapes": [...], "pen": {...}}, coordinates in mm, y down. On a blank page
they're paper coordinates; drawn on a picture they're the picture's own (they move with it).
    {"type": "line", "x1", "y1", "x2", "y2"}
    {"type": "rect", "x", "y", "w", "h"}
    {"type": "ellipse", "cx", "cy", "rx", "ry"}
    {"type": "path", "points": [[x, y], ...]}             freehand
    {"type": "text", "x", "y", "text", "size", "font", "align"}
        (x, y) = the left (or centre / right) of the first line's baseline; size = capital height, mm
Every shape may also have:
    "mode": "line" (default) | "fill" (painted solid) | "hatch" (an open fill) | "single" (outline
            lettering as one line down each stroke)
    "weight": mm; lines and single-stroke letters thicker than the pen are painted as a band this wide
    "spacing": mm between hatch rows (default: twice the pen's line)
"""
import math
import warnings
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from svgelements import Path as SvgPath

import img2gcode as ig
from hub.config import PEN_TYPES, pen_line_width

FONT_DIR = Path(__file__).with_name("fonts")
# key: (label, file, kind, group)
FONTS = {
    "sans": ("Sans", "HersheySans1.svg", "stroke", "Single-stroke"),
    "serif": ("Serif", "HersheySerifMed.svg", "stroke", "Single-stroke"),
    "readable": ("Readability", "EMSReadability.svg", "stroke", "Single-stroke"),
    "tech": ("Tech", "EMSTech.svg", "stroke", "Single-stroke"),
    "felix": ("Felix titling", "EMSFelix.svg", "stroke", "Single-stroke"),
    "script": ("Script", "HersheyScript1.svg", "stroke", "Single-stroke"),
    "allure": ("Allure", "EMSAllure.svg", "stroke", "Single-stroke"),
    "gothic": ("Gothic English", "HersheyGothEnglish.svg", "stroke", "Single-stroke"),
    "bebas": ("Bebas Neue", "outline/BebasNeue-Regular.ttf", "outline", "Display"),
    "anton": ("Anton", "outline/Anton-Regular.ttf", "outline", "Display"),
    "alfaslab": ("Alfa Slab One", "outline/AlfaSlabOne-Regular.ttf", "outline", "Signwriting"),
    "lobster": ("Lobster", "outline/Lobster-Regular.ttf", "outline", "Signwriting"),
    "kaushan": ("Kaushan Script (brush)", "outline/KaushanScript-Regular.ttf", "outline", "Signwriting"),
    "pacifico": ("Pacifico", "outline/Pacifico-Regular.ttf", "outline", "Script"),
    "dancing": ("Dancing Script", "outline/DancingScript.ttf", "outline", "Script"),
    "greatvibes": ("Great Vibes", "outline/GreatVibes-Regular.ttf", "outline", "Script"),
}
LINE_GAP = 1.6
INK_DARK = "#232629"


# single-stroke scripts whose letters join up: kerning them would break the joins
JOINED = {"script", "allure"}
JOINED_OUTLINE = {"lobster", "pacifico", "dancing", "greatvibes", "kaushan"}   # connected scripts (shaped, so kerning is fine)
FEATURE_NAMES = {"dlig": "Extra ligatures", "salt": "Alternate letters", "swsh": "Swashes", "liga": "Ligatures",
                 "calt": "Joined forms", "onum": "Old-style figures", "smcp": "Small capitals", "case": "Capital forms"}


def font_list():
    """The fonts for the text panel: [{key, label, kind, group, kerns, features: [{tag, label}]}]. features are
    the optional extras the font has (stylistic sets and alternates, extra ligatures...)."""
    out = []
    for k, v in FONTS.items():
        item = {"key": k, "label": v[0], "kind": v[2], "group": v[3], "kerns": k not in JOINED,
                "joins": k in JOINED or k in JOINED_OUTLINE, "features": []}
        if v[2] == "outline":
            item["features"] = font(k)["features"]
        out.append(item)
    return out


# ------------------------------------------------------------------ fonts
@lru_cache(maxsize=None)
def font(key):
    """-> {"kind", "cap", "space", "glyphs": {char: (advance, [Nx2 arrays])}} in font units, y up.
    Single-stroke glyphs are open polylines; outline fonts also carry a HarfBuzz font for shaping and
    give their glyphs by id (outline(f, gid): closed contours, TrueType winding)."""
    label, name, kind, _ = FONTS.get(key, FONTS["sans"])
    if kind == "outline":
        return _ttf(name)
    root = ET.parse(FONT_DIR / name).getroot()
    ns = {"s": "http://www.w3.org/2000/svg"}
    f = root.find(".//s:font", ns)
    default_adv = float(f.get("horiz-adv-x", 500))
    glyphs = {}
    for g in f.findall("s:glyph", ns):
        ch = g.get("unicode")
        if not ch or len(ch) != 1:
            continue
        adv = float(g.get("horiz-adv-x", default_adv))
        strokes = []
        d = g.get("d")
        if d:
            for sub in SvgPath(d).as_subpaths():
                pts = []
                for seg in sub:
                    t = type(seg).__name__
                    if t == "Move":
                        pts = pts or [[seg.end.x, seg.end.y]]
                    elif t in ("Line", "Close"):
                        pts.append([seg.end.x, seg.end.y])
                    else:
                        # a curve: sample it (svgelements' exact arc length is very slow; the chord will do)
                        n = max(4, int(1.5 * math.hypot(seg.end.x - seg.start.x, seg.end.y - seg.start.y) / 25))
                        pts += [[seg.point(k / n).x, seg.point(k / n).y] for k in range(1, n + 1)]
                if len(pts) >= 2:
                    strokes.append(np.array(pts, float))
        glyphs[ch] = (adv, strokes)
    cap = max((float(p[:, 1].max()) for p in glyphs.get("H", (0, []))[1]), default=700.0)
    out = {"kind": "stroke", "key": key, "cap": cap, "space": glyphs.get(" ", (cap * 0.5, []))[0], "glyphs": glyphs,
           "profiles": {}, "pairs": {}}
    if key not in JOINED:
        out["target"] = _typical_gap(out)
    return out


class _Flatten:
    """A fontTools pen that keeps each contour as a polyline (curves cut into short chords)."""

    def __new__(cls, gs):
        from fontTools.pens.basePen import BasePen

        class Pen(BasePen):
            def __init__(self, gs):
                super().__init__(gs)
                self.contours, self.cur = [], []

            def _moveTo(self, p):
                self.cur = [p]

            def _lineTo(self, p):
                self.cur.append(p)

            def _curveToOne(self, p1, p2, p3):
                p0 = self.cur[-1]
                for k in range(1, 9):
                    t = k / 8
                    a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
                    self.cur.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))

            def _qCurveToOne(self, p1, p2):
                p0 = self.cur[-1]
                for k in range(1, 7):
                    t = k / 6
                    a, b, c = (1 - t) ** 2, 2 * (1 - t) * t, t * t
                    self.cur.append((a * p0[0] + b * p1[0] + c * p2[0], a * p0[1] + b * p1[1] + c * p2[1]))

            def _closePath(self):
                if len(self.cur) >= 3:
                    self.contours.append(np.array(self.cur + [self.cur[0]], float))
                self.cur = []

            _endPath = _closePath

        return Pen(gs)


def _ttf(name):
    import uharfbuzz as hb
    from fontTools.ttLib import TTFont

    path = FONT_DIR / name
    tt = TTFont(path)
    face = hb.Face(hb.Blob.from_file_path(str(path)))
    hbfont = hb.Font(face)                        # scale = units per em: positions come in font units
    os2 = tt["OS/2"] if "OS/2" in tt else None
    cap = float(getattr(os2, "sCapHeight", 0) or 0)
    if not cap:
        gs = tt.getGlyphSet()
        pen = _Flatten(gs)
        gs[tt.getBestCmap().get(ord("H"), ".notdef")].draw(pen)
        cap = max((float(c[:, 1].max()) for c in pen.contours), default=700.0)
    # the optional extras: stylistic sets (with the names the designer gave them) and alternates
    feats = []
    if "GSUB" in tt:
        names = tt["name"] if "name" in tt else None
        gsub = tt["GSUB"].table
        latin = {g: chr(c) for c, g in tt.getBestCmap().items() if c <= 0x24F and chr(c).isalpha()}
        seen = set()
        for fr in gsub.FeatureList.FeatureRecord:
            tag = fr.FeatureTag
            if tag in seen:
                continue
            seen.add(tag)
            # which letters it changes: offer it only if that's some Latin ones, and say which
            cover, contextual = set(), False
            for li in fr.Feature.LookupListIndex:
                for st in gsub.LookupList.Lookup[li].SubTable:
                    st = getattr(st, "ExtSubTable", st)
                    keys = next((getattr(st, a) for a in ("mapping", "alternates", "ligatures") if getattr(st, a, None)), None)
                    if keys:
                        cover |= set(keys)
                    else:
                        contextual = True
            letters = sorted({latin[g] for g in cover if g in latin})
            if not letters and not contextual:
                continue
            label = None
            if tag.startswith("ss") and tag[2:].isdigit():
                nid = getattr(getattr(fr.Feature, "FeatureParams", None), "UINameID", None)
                label = names.getDebugName(nid) if names and nid else None
                if not label or ":" in label or len(label) < 3:       # unnamed, or a placeholder name
                    label = f"Style set {int(tag[2:])}"
            elif tag in ("dlig", "salt", "swsh", "onum", "smcp"):
                label = FEATURE_NAMES[tag]
            if label:
                some = letters if len(letters) <= 8 else letters[:6] + ["…"]
                feats.append({"tag": tag, "label": label, "letters": " ".join(some)})
    return {"kind": "outline", "cap": cap, "tt": tt, "gs": tt.getGlyphSet(), "order": tt.getGlyphOrder(), "hb": hbfont,
            "outlines": {}, "features": feats}


def outline(f, gid):
    """An outline font's glyph by id -> closed contours, font units (cached)."""
    if gid not in f["outlines"]:
        pen = _Flatten(f["gs"])
        name = f["order"][gid] if 0 <= gid < len(f["order"]) else ".notdef"
        f["gs"][name].draw(pen)
        f["outlines"][gid] = pen.contours
    return f["outlines"][gid]


# ------------------------------------------------------------------ kerning single-stroke fonts
# The Hershey and EMS fonts have no kerning data. Instead each letter's shape is measured: in thin
# horizontal bands, how far its ink reaches to the left and right. For a pair, the gap in each band is
# then known, and a pair with a big hole (T next to o, A next to V, L next to T) is closed up towards the
# font's usual gap, while a pair that would touch is opened. Pairs that already look normal are left be.
BANDS = 24


def _profile(f, ch):
    if ch not in f["profiles"]:
        cap = f["cap"]
        lo, hi = -0.5 * cap, 1.45 * cap
        left = np.full(BANDS, np.nan)
        right = np.full(BANDS, np.nan)
        for p in f["glyphs"].get(ch, (0, []))[1]:
            seg = np.diff(p, axis=0)
            n = np.maximum(1, (np.hypot(*seg.T) / (cap / 80)).astype(int))
            pts = np.vstack([p[k] + seg[k] * (np.arange(n[k])[:, None] / n[k]) for k in range(len(seg))] + [p[-1:]])
            band = np.clip(((pts[:, 1] - lo) / (hi - lo) * BANDS).astype(int), 0, BANDS - 1)
            for b in np.unique(band):
                xs = pts[band == b, 0]
                left[b] = np.nanmin([left[b], xs.min()])
                right[b] = np.nanmax([right[b], xs.max()])
        f["profiles"][ch] = (left, right)
    return f["profiles"][ch]


def _gaps(f, a, b):
    """Gaps (font units) between letter a's right side and b's left, in each band both have ink. A
    band is compared with its neighbours too, so diagonals (A, V, slopes) keep their clearance."""
    la, ra = _profile(f, a)
    lb, rb = _profile(f, b)
    adv = f["glyphs"].get(a, (f["space"], []))[0]
    pad = lambda v: np.concatenate([[np.nan], v, [np.nan]])
    with warnings.catch_warnings():                             # bands with no ink at all are NaN, and that's fine
        warnings.simplefilter("ignore", RuntimeWarning)
        ra_w = np.nanmax(np.vstack([pad(ra)[k:k + BANDS] for k in range(3)]), axis=0)
        lb_w = np.nanmin(np.vstack([pad(lb)[k:k + BANDS] for k in range(3)]), axis=0)
    g = (adv - ra_w) + lb_w
    return g[np.isfinite(g)]


def _effective(g):
    s = np.sort(g)
    return float(np.mean(s[:2])) if len(s) else None


def _typical_gap(f):
    pairs = ["nn", "nm", "HH", "ll", "il", "ni", "oo", "on", "ho", "IH", "mn", "dn", "ue"]
    vals = [_effective(_gaps(f, a, b)) for a, b in pairs if a in f["glyphs"] and b in f["glyphs"]]
    vals = [v for v in vals if v is not None]
    return float(np.median(vals)) if vals else f["cap"] * 0.15


def stroke_kern(f, a, b):
    """Extra space (font units, - = closer) between single-stroke letters a and b."""
    if "target" not in f or a == " " or b == " ":
        return 0.0
    key = a + b
    if key not in f["pairs"]:
        g = _gaps(f, a, b)
        k = 0.0
        if len(g):
            eff, tight, cap, target = _effective(g), float(g.min()), f["cap"], f["target"]
            if eff > 1.4 * target:                              # a hole: close it up, not quite all the way
                k = -0.8 * (eff - 1.15 * target)
            k = max(k, -0.4 * cap)
            clearance = 0.08 * cap                              # and never let them touch
            if tight + k < clearance:
                k = clearance - tight
        f["pairs"][key] = k
    return f["pairs"][key]


# ------------------------------------------------------------------ text layout
def _line_stroke(f, line, kern, track):
    """Single-stroke line -> [(x, parts)], advance; font units (track already in font units)."""
    out, x = [], 0.0
    for n, ch in enumerate(line):
        adv, parts = f["glyphs"].get(ch, f["glyphs"].get("?", (f["space"], [])))
        out.append((x, 0.0, parts))
        x += adv + track
        if kern and n + 1 < len(line):
            x += stroke_kern(f, ch, line[n + 1])
    return out, x - (track if line else 0.0)


def _line_outline(f, line, kern, track, features):
    """Outline-font line, shaped by HarfBuzz (kerning, ligatures, joined forms, marks) -> [(x, y, parts)], advance."""
    import uharfbuzz as hb

    if not line:
        return [], 0.0
    buf = hb.Buffer()
    buf.add_str(line)
    buf.guess_segment_properties()
    feats = {"kern": bool(kern)}
    feats.update({t: True for t in features or []})
    hb.shape(f["hb"], buf, feats)
    out, x = [], 0.0
    infos, poss = buf.glyph_infos, buf.glyph_positions
    for n, (info, pos) in enumerate(zip(infos, poss)):
        out.append((x + pos.x_offset, pos.y_offset, outline(f, info.codepoint)))
        x += pos.x_advance
        if track and n + 1 < len(infos) and infos[n + 1].cluster != info.cluster:
            x += track                                          # between letters, not inside a ligature
    return out, x


def text_geometry(s):
    """-> (open polylines, closed contours) in mm, y down.
    Options on the shape: kern (default on), track (extra mm between letters), leading (line spacing,
    a multiple of the letter height; default 1.6), features (an outline font's extras, by tag)."""
    key = s.get("font") or "sans"
    f = font(key)
    size = max(0.5, float(s.get("size") or 6))
    k = size / f["cap"]
    kern = s.get("kern", True) is not False
    track = float(s.get("track") or 0) / k
    leading = float(s.get("leading") or LINE_GAP)
    out = []
    for n, line in enumerate(str(s.get("text") or "").split("\n")):
        if f["kind"] == "stroke":
            placed, width = _line_stroke(f, line, kern, track)
        else:
            placed, width = _line_outline(f, line, kern, track, s.get("features"))
        x0 = float(s["x"]) - {"centre": width * k / 2, "right": width * k}.get(s.get("align"), 0.0)
        y0 = float(s["y"]) + n * size * leading
        for gx, gy, parts in placed:
            out += [np.column_stack([x0 + (gx + p[:, 0]) * k, y0 - (gy + p[:, 1]) * k]) for p in parts]
    return (out, []) if f["kind"] == "stroke" else ([], out)


def geometry(s):
    """A shape -> (open polylines, closed contours), mm."""
    t = s.get("type")
    try:
        if t == "line":
            return [np.array([[s["x1"], s["y1"]], [s["x2"], s["y2"]]], float)], []
        if t == "rect":
            x, y, w, h = (float(s[k]) for k in ("x", "y", "w", "h"))
            return [], [np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]], float)]
        if t == "ellipse":
            cx, cy, rx, ry = (float(s[k]) for k in ("cx", "cy", "rx", "ry"))
            n = max(24, int(2 * math.pi * max(abs(rx), abs(ry)) / 0.8))      # chords about 0.8 mm
            a = np.linspace(0, 2 * math.pi, n + 1)
            return [], [np.column_stack([cx + rx * np.cos(a), cy + ry * np.sin(a)])]
        if t == "path":
            p = np.array(s.get("points") or [], float)
            return ([p] if len(p) >= 2 else []), []
        if t == "text":
            return text_geometry(s)
    except (KeyError, TypeError, ValueError):
        pass
    return [], []


# ------------------------------------------------------------------ painting areas
def _raster(strokes, contours, weight, res):
    """Rasterise the shape's area at res px/mm: contours filled (non-zero winding, so holes stay
    open and overlaps stay filled), strokes as bands `weight` wide. -> (mask uint8, (ox, oy))."""
    pts = np.vstack(strokes + contours)
    pad = weight + 2.0
    x0, y0 = pts.min(axis=0) - pad
    x1, y1 = pts.max(axis=0) + pad
    w, h = int((x1 - x0) * res) + 2, int((y1 - y0) * res) + 2
    to_px = lambda p: np.round((p - (x0, y0)) * res * 16).astype(np.int32)       # 4 bits of subpixel
    mask = np.zeros((h, w), np.uint8)
    if contours:
        acc = np.zeros((h, w), np.int16)
        for c in contours:
            one = np.zeros((h, w), np.uint8)
            cv2.fillPoly(one, [to_px(c).reshape(-1, 1, 2)], 1, cv2.LINE_8, 4)
            area = 0.5 * float(np.sum(c[:-1, 0] * c[1:, 1] - c[1:, 0] * c[:-1, 1]))
            acc += one.astype(np.int16) * (1 if area >= 0 else -1)
        mask[acc != 0] = 1
    if strokes:
        th = max(1, int(round(weight * res)))
        for p in strokes:
            cv2.polylines(mask, [to_px(p).reshape(-1, 1, 2)], False, 1, th, cv2.LINE_8, 4)
            for q in (p[0], p[-1]):                                # round ends
                cv2.circle(mask, tuple(int(v) for v in to_px(q)), th * 8, 1, -1, cv2.LINE_8, 4)
    return mask, (x0, y0)


def _join_rows(segs, mask, gap):
    """Hatch segments (in row order) -> fewer, longer strokes: carry on into the next row when its
    nearer end is close and the way there stays inside the area."""
    out, cur = [], None
    for s in segs:
        if cur is not None:
            a, b = s, s[::-1]
            s = a if np.hypot(*(a[0] - cur[-1])) <= np.hypot(*(b[0] - cur[-1])) else b
            if np.hypot(*(s[0] - cur[-1])) <= gap:
                t = np.linspace(0, 1, 7)[1:-1, None]
                mid = np.round(cur[-1] + t * (s[0] - cur[-1])).astype(int)
                ok = all(0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and mask[y, x] for x, y in mid)
                if ok:
                    cur = np.vstack([cur, s])
                    continue
            out.append(cur)
        cur = s
    if cur is not None:
        out.append(cur)
    return out


def paint(strokes, contours, mode, line_w, weight=0.0, spacing=None, angle=45.0, measured=None, rules=None):
    """Fill, hatch or trace an area. -> polylines in mm.
    line_w = the line the pen leaves (mm): fills keep that far in from the edge (half of it) so the
    ink doesn't spill over, and solid fills pack their rows that close."""
    # outlines are traced on the raster: fine enough that the traced edge is true to well under the pen
    res = 24.0 if mode == "outline" else float(np.clip(4.0 / max(line_w, 0.05), 5.0, 20.0))
    pts = np.vstack(strokes + contours)
    span = (pts.max(axis=0) - pts.min(axis=0)) + 2 * (weight + 2)
    if span[0] * span[1] * res * res > 8e6:                       # keep the raster a sensible size
        res = math.sqrt(8e6 / (span[0] * span[1]))
    mask, (ox, oy) = _raster(strokes, contours, max(weight, line_w), res)
    if measured is not None:                                      # how thick the letters are
        dist = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
        ridge = (dist > 0) & (dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8)))
        if ridge.any():
            measured["stroke_mm"] = 2.0 * float(np.median(dist[ridge])) / res
    if mode == "measure":
        return []
    back = lambda p: p / res + (ox, oy)
    out = []
    if mode == "outline":
        # the merged shape's edges: outer borders and the holes in letters, smoothed off the pixel grid
        cnts, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        for c in cnts:
            if len(c) < 6:
                continue
            c = c[:, 0, :].astype(float)
            c = ig._smooth(np.vstack([c, c[:1]]), 1.8, True)
            c = cv2.approxPolyDP(c.astype(np.float32).reshape(-1, 1, 2), 0.3, True)[:, 0, :].astype(float)
            out.append(back(np.vstack([c, c[:1]])))
        return out
    if mode == "single":
        gray = (255 - mask * 255).astype(np.uint8)
        for p in ig.centreline_paths(gray, 1.0, 0.6, 2.0 * res, threshold=0.5):
            out.append(back(p))
        return out
    r = max(1, int(round(line_w / 2 * res)))
    inner = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
    if not inner.any():                                            # thinner than the pen: one line will do
        inner = mask
    cnts, _ = cv2.findContours(inner, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    for c in cnts:
        if len(c) < 3:
            continue
        c = cv2.approxPolyDP(c, max(0.5, 0.08 * res), True)[:, 0, :].astype(float)
        out.append(back(np.vstack([c, c[:1]])))
    gap_mm = (spacing or 2.0 * line_w) if mode == "hatch" else 0.85 * line_w
    rules = rules or {}
    if rules.get("gap"):                                      # the pen needs clear paper between rows
        gap_mm = max(gap_mm, line_w + rules["gap"])
    gray = (255 - inner * 255).astype(np.uint8)
    segs = ig.hatch_paths(gray, max(1.0, gap_mm * res), 1, 0, min_run=1, angle=angle - 45.0,
                          interleave=bool(rules.get("interleave")), join=False)
    # rows join up into back-and-forth strokes, unless the pen goes one way only (or rows are interleaved)
    rows = segs if rules.get("one_way") or rules.get("interleave") else _join_rows(segs, inner, 2.5 * gap_mm * res)
    for p in rows:
        out.append(back(p))
    return out


def shape_paths(s, line_w, rules=None):
    """A shape, drawn in its mode -> (polylines mm, hint dict). rules: the pen's (gap, one_way, interleave)."""
    strokes, contours = geometry(s)
    if not strokes and not contours:
        return [], {}
    mode = s.get("mode") or "line"
    weight = float(s.get("weight") or 0)
    hint = {}
    if mode == "line" and weight <= line_w * 1.2:
        if contours and s.get("type") == "text":
            # outline lettering: the outer edge of the letters as one shape, so where strokes overlap
            # or script letters join there's no line through them (and say how thick they are)
            return paint([], contours, "outline", line_w, measured=hint), hint
        return strokes + contours, hint                            # just draw them
    if mode == "single" and not contours:
        return strokes, hint                                       # single-stroke already
    if mode == "line":
        # a thick line, letter or outline: paint a band that wide along every line (and edge)
        return paint(strokes + contours, [], "fill", line_w, weight=weight, measured=hint, rules=rules), hint
    spacing = float(s["spacing"]) if s.get("spacing") not in (None, "") else None
    return paint(strokes, contours, mode, line_w, weight=weight, spacing=spacing, measured=hint, rules=rules), hint


def bbox(paths):
    if not paths:
        return None
    a = np.vstack(paths)
    return [round(float(v), 2) for v in (a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max())]


def pen_of(pen, speeds, media=None):
    """The drawing's pen -> (pen dict for the job, draw speed in mm/s, line it leaves in mm, rules). A named pen's
    preset (the hub puts its current profile on the pen) decides its width, bleed and speed, and the
    rules for laying its lines: gap, one way, drying time (rows interleaved)."""
    pen = dict(pen or {})
    prof = pen.get("profile") if isinstance(pen.get("profile"), dict) else None
    kind = prof or PEN_TYPES.get(pen.get("type") or "", {})
    num = lambda v, d: d if v in (None, "") else float(v)
    if prof:
        width, bleed = num(prof.get("width"), 0.4), num(prof.get("bleed"), 0.0)
        speed = num(pen.get("speed"), num(prof.get("speed"), float(speeds.get("draw", 30.0))))
    else:
        width = float(pen.get("width") or kind.get("width", 0.4))
        bleed = num(pen.get("bleed"), kind.get("bleed", 0.0))
        speed = num(pen.get("speed"), float(speeds.get("draw", 30.0)))
    med = media or {}
    bleed *= float(med.get("bleed", 1.0))                  # the paper type: more or less spread than printer paper
    line_w = pen_line_width(width, bleed, speed)
    rules = {"gap": num(prof.get("gap"), 0.0), "one_way": bool(prof.get("one_way")),
             "interleave": num(prof.get("dry"), 0.0) * float(med.get("dry", 1.0)) > 0} if prof else {}
    info = {"color": (pen.get("color") or INK_DARK).lower(), "width": round(width, 2),
            "name": (pen.get("name") or "").strip(), "type": pen.get("type") or "", "line": round(line_w, 2)}
    if prof:
        info["label"] = prof.get("label") or ""
    if prof and num(prof.get("dot"), 0.0):
        info["dot"] = round(num(prof.get("dot"), 0.0) * float(med.get("bleed", 1.0)), 2)
    return info, speed, line_w, rules


def doc_paths(doc, speeds):
    """speeds: {"draw", "travel"} in mm/s -> (ordered polylines mm, boxes per shape, hints per shape, pen info, speed)."""
    pen, speed, line_w, rules = pen_of(doc.get("pen"), speeds, doc.get("media") if isinstance(doc.get("media"), dict) else None)
    paths, kept, boxes, hints = [], [], [], []
    for s in doc.get("shapes") or []:
        ps, hint = shape_paths(s, line_w, rules)
        boxes.append(bbox(ps) or bbox(sum(geometry(s), [])))
        hints.append({k: round(v, 2) for k, v in hint.items()})
        # a wet pen's filled shapes keep their row order (alternate rows first); the rest is tidied
        if rules.get("interleave") and (s.get("mode") in ("fill", "hatch") or float(s.get("weight") or 0) > line_w * 1.2):
            kept += ps
        else:
            paths += ps
    return ig.order_paths(paths, reverse=not rules.get("one_way")) + kept, boxes, hints, pen, speed


def generate(doc, speeds):
    """Document, speeds ({"draw", "travel"}, mm/s) -> (G-code text, info): "pens", "boxes" (each shape's
    bounding box, mm), "hints"."""
    paths, boxes, hints, pen, speed = doc_paths(doc, speeds)
    body = ig.program_ops(paths, speed, float(speeds.get("travel", 60.0)))
    return "\n".join(ig.op_text(o) for o in body), {"pens": [pen], "boxes": boxes, "hints": hints}
