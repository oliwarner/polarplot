"""Image -> G-code, run in a worker process (OpenCV work must not stall the server).

A job draws with one or more pens ("inks"). Each ink takes its lines from one of:
- the whole picture (its tones, like a single-pen job), less any colours other pens have picked;
- one colour of it: the picture is split into N colours (k-means in Lab, paper white kept out) and
  each colour becomes a grey map of how much of that pen's colour belongs there;
- colours picked by hand ("pick"): every pixel that is some tint of a picked colour (within a
  tolerance of the white -> colour line in Lab).
The usual styles (hatch, contour, halftone, fuzz, centreline) turn that grey map into lines. Each ink
can override any of the job's style settings. Inks are drawn in order; a pen change between them is
an `M6 T<n>` line (n indexes the job's pens).
"""
import hashlib
import os
import pickle
from pathlib import Path

import cv2
import numpy as np

import img2gcode as ig
from hub.config import DATA_DIR, PEN_TYPES, pen_line_width

MAX_PX = 1200
MAX_COLOURS = 8
INK_DARK = "#232629"           # the default pen: a black fineliner, more or less
PAPER_LAB = np.array([255.0, 128.0, 128.0], np.float32)   # white, in OpenCV's 8-bit Lab
INKED = 18.0                   # Lab distance from white below which a pixel is paper


def decode_image(data):
    """Uploaded bytes -> uint8 image, BGR if it has colour (else grey); transparent areas count as
    white paper. None if it can't be read."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        return None
    if img.dtype != np.uint8:
        img = cv2.convertScaleAbs(img, alpha=255.0 / max(1, float(img.max())))
    if img.ndim == 3 and img.shape[2] == 4:
        a = img[:, :, 3:4].astype(np.float32) / 255.0
        img = (img[:, :, :3].astype(np.float32) * a + 255.0 * (1 - a)).astype(np.uint8)
    if img.ndim == 3:
        spread = img.max(axis=2).astype(np.int16) - img.min(axis=2)
        # a grey picture saved as colour. Count clearly coloured pixels rather than look at the
        # typical one: a little red correction on a page of black writing must keep its colour.
        if np.count_nonzero(spread > 40) < max(50, 0.0005 * spread.size):
            img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return ig.limit_size(img, MAX_PX)


DEFAULT_PARAMS = dict(mode="hatch", width=150.0, height=200.0, margin=5.0, pen=1.5, levels=4, layers=3,
                      spacing=None, blur=1.5, simplify=1.0, min_len=3.0, amplitude=None, contrast=True,
                      invert=False, speed=30.0, travel_speed=60.0, rotate=0, colors=1, inks=None, match_pens=False,
                      stretch=False, trim=False, threshold=None, drawing=None, crop=None, media=None, cutout=False)
# style settings an ink may set for itself ("" or missing = the job's)
INK_KEYS = ("mode", "width", "spacing", "angle", "levels", "layers", "amplitude", "blur", "simplify", "min_len",
            "threshold", "speed", "bleed", "type")
ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


# ------------------------------------------------------------------ colours
def hex_to_bgr(h):
    h = h.lstrip("#")
    return [int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)]


def bgr_to_hex(c):
    b, g, r = [int(round(min(255, max(0, v)))) for v in c]
    return f"#{r:02x}{g:02x}{b:02x}"


def _lab(bgr_list):
    return cv2.cvtColor(np.uint8([bgr_list]), cv2.COLOR_BGR2LAB)[0].astype(np.float32)


_cache = {}


def separate_cached(key, img, n, centres_hex=None):
    """separate(), remembered for the last few pictures (moving a slider regenerates everything)."""
    k = (key, n, tuple(centres_hex or ()))
    if k not in _cache:
        if len(_cache) > 6:
            _cache.pop(next(iter(_cache)))
        _cache[k] = separate(img, n, centres_hex)
    return _cache[k]


def separate(img, n, centres_hex=None):
    """Split a picture into n ink colours. -> (palette hex list, [grey uint8 map per colour]).
    centres_hex: use these colours (the chosen pens) instead of finding them."""
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    smooth = cv2.medianBlur(img, 5) if min(img.shape[:2]) > 100 else img
    lab = cv2.cvtColor(smooth, cv2.COLOR_BGR2LAB).astype(np.float32)
    flat = lab.reshape(-1, 3)
    paper_lab = paper_of(flat)                      # off-white paper (a photo, a scan) isn't ink
    if centres_hex:
        centres = _lab([hex_to_bgr(h) for h in centres_hex])
    else:
        inked = flat[(np.linalg.norm(flat - paper_lab, axis=1) > INKED) & (np.linalg.norm(flat - PAPER_LAB, axis=1) > INKED)]
        if len(inked) < n:
            inked = flat
        if len(inked) > 40000:
            inked = inked[np.random.default_rng(0).choice(len(inked), 40000, replace=False)]
        cv2.setRNGSeed(1)
        k = min(n, len(np.unique(inked.round(), axis=0)))
        _, _, centres = cv2.kmeans(np.ascontiguousarray(inked), max(1, k), None,
                                   (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.5), 3,
                                   cv2.KMEANS_PP_CENTERS)
        centres = centres[np.argsort(-centres[:, 0])]          # light first: lighter inks go down first
    # Each pixel is read as some amount t of one ink on white paper: the ink whose white -> ink line
    # passes closest to it. t is its tone on that ink's layer; near-white pixels stay paper.
    paper = np.linalg.norm(flat - paper_lab, axis=1) <= INKED
    best = np.full(len(flat), np.inf, np.float32)
    label = np.zeros(len(flat), np.int32)
    amount = np.zeros(len(flat), np.float32)
    d = flat - paper_lab
    for i, c in enumerate(centres):
        v = c - paper_lab
        t = np.clip((d @ v) / max(float(v @ v), 1e-6), 0.0, 1.0)
        r = np.sum((d - t[:, None] * v) ** 2, axis=1)
        closer = r < best
        best[closer], label[closer], amount[closer] = r[closer], i, t[closer]
    label[paper] = -1
    label, amount = label.reshape(img.shape[:2]), amount.reshape(img.shape[:2])
    bgr_c = cv2.cvtColor(np.uint8([centres.clip(0, 255)]), cv2.COLOR_LAB2BGR)[0].astype(np.float32)
    kernel = np.ones((3, 3), np.uint8)
    grays = []
    for i in range(len(centres)):
        mask = cv2.morphologyEx((label == i).astype(np.uint8), cv2.MORPH_OPEN, kernel)   # lose specks
        grays.append((255.0 * (1.0 - amount * mask)).astype(np.uint8))
    if centres_hex:
        return [h.lower() for h in centres_hex], grays
    return [bgr_to_hex(c) for c in bgr_c], grays


def paper_of(flat_lab):
    """The paper's colour (Lab): what most of the picture is, if that's light; else white. A photo
    or scan of a page is off-white, often unevenly."""
    sample = flat_lab[:: max(1, len(flat_lab) // 50000)]
    med = np.median(sample, axis=0)
    return med.astype(np.float32) if med[0] > 150 else PAPER_LAB


def palette_of(img, n=10):
    """The picture's main colours, for picking by hand: [{color, share}], most used first; paper
    white left out. share = fraction of the inked pixels."""
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    small = ig.limit_size(img, 300)
    flat = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3)
    paper = paper_of(flat)
    inked = flat[(np.linalg.norm(flat - PAPER_LAB, axis=1) > INKED) & (np.linalg.norm(flat - paper, axis=1) > INKED * 1.5)]
    if len(inked) < 4:
        return []
    k = min(n, len(np.unique(inked.round(), axis=0)))
    cv2.setRNGSeed(1)
    _, lab, centres = cv2.kmeans(np.ascontiguousarray(inked), max(1, k), None,
                                 (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5), 2,
                                 cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(lab.ravel(), minlength=len(centres)).astype(float)
    # a tint of a stronger colour (the soft edge of a black line is grey) is that colour: picking it
    # takes its tints too, so fold them in
    strong = np.argsort(-np.linalg.norm(centres - paper, axis=1))
    kept = []
    for j in strong:
        for i in kept:
            v = centres[i] - paper
            t = float((centres[j] - paper) @ v) / max(float(v @ v), 1e-6)
            if 0 < t <= 1 and np.linalg.norm(centres[j] - paper - t * v) < 12:
                counts[i] += counts[j]
                counts[j] = 0
                break
        else:
            kept.append(j)
    bgr = cv2.cvtColor(np.uint8([centres.clip(0, 255)]), cv2.COLOR_LAB2BGR)[0]
    order = np.argsort(-counts)
    return [{"color": bgr_to_hex(bgr[i]), "share": round(float(counts[i]) / len(inked), 3)}
            for i in order if counts[i] > 0]


def pick_layer(img, picks, tol, exact=False):
    """Grey map of the pixels that are a tint of one of the picked colours (hex): how much of that
    colour is there, as in separate(). tol: how far (Lab units) a pixel may sit off the white ->
    colour line and still count. exact: only that colour itself (within tol), not its tints: for
    colours that are tints of each other (a light and a dark blue). -> (grey uint8, claimed bool mask)."""
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3)
    if exact:
        want = _lab([hex_to_bgr(h) for h in picks])
        near = np.min(np.linalg.norm(lab[:, None, :] - want[None, :, :], axis=2), axis=1) <= max(0.5, float(tol))
        claimed = near.reshape(img.shape[:2])
        return (255 * (1 - claimed)).astype(np.uint8), claimed
    paper = paper_of(lab)
    d = lab - paper
    amount = np.zeros(len(lab), np.float32)
    best = np.full(len(lab), np.inf, np.float32)
    for c in _lab([hex_to_bgr(h) for h in picks]):
        v = c - paper
        vv = max(float(v @ v), 1e-6)
        t = np.clip((d @ v) / vv, 0.0, 1.0)
        r = np.sqrt(np.sum((d - t[:, None] * v) ** 2, axis=1))
        ok = (r <= tol) & (r < best)
        best[ok], amount[ok] = r[ok], t[ok]
    claimed = (amount > 0) & (np.linalg.norm(d, axis=1) > INKED)
    shape = img.shape[:2]
    claimed = cv2.morphologyEx(claimed.reshape(shape).astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) > 0
    gray = (255.0 * (1.0 - amount.reshape(shape) * claimed)).astype(np.uint8)
    return gray, claimed


# ------------------------------------------------------------------ a PDF page's own lines
# A PDF page loaded in the editor is a picture (its render) plus its vector paths, kept next to it as
# <image>.vec.json: {"w", "h": page mm, "paths": [[[x, y], ...], ...] page mm, "colors": [hex]}.
def vector_file(image_path):
    p = Path(image_path)
    return p.with_name(p.stem + ".vec.json")


def source_file(image_path):
    """Where a picture came from, kept next to it: <image>.src.json
    {"kind": "image" | "pdf", "file": the original (an uploaded image, or the PDF), "name", and for a
    PDF "page" and "pages"}. "file" is relative to the hub's data folder, or (in a job's folder, where
    the original is copied) a bare file name next to it."""
    p = Path(image_path)
    return p.with_name(p.stem + ".src.json")


def load_vector(image_path):
    f = vector_file(image_path)
    if not f.exists():
        return None
    import json
    v = json.loads(f.read_text())
    from hub.documents import VEC_VERSION
    if v.get("v", 1) < VEC_VERSION:
        v = _reread_vector(image_path, f, v)
    v["paths"] = [np.asarray(q, float) for q in v["paths"]]
    return v


def _reread_vector(image_path, f, v):
    """A PDF page's lines read by an older version (before clipping, text registration): read them
    again from the PDF (once)."""
    import json
    from hub import documents
    src = pdf_of(image_path)
    if not src:
        return v
    try:
        page = documents.pdf_vector(src[0], src[1])
    except Exception:  # noqa
        return v
    new = {"w": v["w"], "h": v["h"], "v": page["v"], "colors": page["colors"], "fills": page["fills"],
           "paths": [np.round(q, 3).tolist() for q in page["paths"]]}
    try:
        tmpf = f.with_suffix(".tmp")
        tmpf.write_text(json.dumps(new))
        tmpf.replace(f)
    except OSError:
        pass
    return new


def _matching(vec, picks, tol=25.0):
    """Which of the page's paths are in one of the picked colours (all of them if none are picked)."""
    if not picks:
        return [True] * len(vec["paths"])
    want = _lab([hex_to_bgr(h) for h in picks])
    have = _lab([hex_to_bgr(c) for c in vec["colors"]]) if vec["colors"] else np.zeros((0, 3), np.float32)
    return [bool(np.min(np.linalg.norm(want - c, axis=1)) <= tol) for c in have]


def fill_colours(vec):
    """A PDF page's fill colours (not white), most area first: the exact colours to pick from."""
    area = {}
    for f in vec.get("fills") or []:
        if f["color"].lower() in ("#ffffff", "#fefefe"):
            continue
        a = 0.0
        for c in f["contours"]:
            q = np.asarray(c, float)
            a += abs(0.5 * float(np.sum(q[:-1, 0] * q[1:, 1] - q[1:, 0] * q[:-1, 1])))
        area[f["color"]] = area.get(f["color"], 0.0) + a
    return [c for c, _ in sorted(area.items(), key=lambda kv: -kv[1])][:16]


def page_scale(vec, w, h):
    """Page mm -> px of its render (w x h px): the render's own dpi (a whole number) when it was one."""
    dpi = w * 25.4 / vec["w"]
    if round(dpi) > 0 and abs(dpi - round(dpi)) < 0.01 * dpi and abs(h * 25.4 / vec["h"] - round(dpi)) < 0.01 * dpi:
        return round(dpi) / 25.4, round(dpi) / 25.4
    return w / vec["w"], h / vec["h"]


def pdf_of(image_path):
    """The PDF a picture is a page of, kept next to it (or in the hub's data folder) -> (path, page) or None."""
    import json
    f = source_file(image_path)
    try:
        src = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    name = src.get("file") or ""
    if src.get("kind") != "pdf" or not name:
        return None
    path = (Path(image_path).parent.parent / name) if "/" in name else (Path(image_path).parent / name)
    return (path, int(src.get("page") or 1)) if path.exists() else None


_RENDERS = {}                  # fine renders of bits of PDF pages, kept while there's room (previews redo them)


class FineFills:
    """Colouring in a PDF's fills finely: a patch's area worked out again from the page itself, many
    times finer than the picture: the picked fills (the top-most at each point, as fill_map), and only
    where the page, rendered that finely, really shows their colour (an outline drawn over a fill's
    edge, thinner than a pixel of the picture, is left out)."""

    def __init__(self, pdf, page, vec, size0, idx, steps, seen=True):
        self.pdf, self.page, self.vec, self.idx, self.seen = pdf, page, vec, set(idx), seen
        self.w0, self.h0 = size0
        self.k = page_scale(vec, *size0)[0]                       # page mm -> picture px (its dpi / 25.4)
        self.steps = steps
        self.hidden = vec.get("_hidden") or set()
        fills = vec.get("fills") or []
        self.boxes = []
        for f in fills:
            a = np.vstack([np.asarray(c, float) for c in f["contours"]])
            self.boxes.append((*a.min(axis=0), *a.max(axis=0)))
        self.cols = {i: _lab([hex_to_bgr(fills[i]["color"])])[0] for i in range(len(fills))}

    def _back(self, box):
        """A box of the picture as drawn -> the same box of the page's render, and the turns to put it back."""
        shapes, (h, w) = [], (self.h0, self.w0)
        for st in self.steps:
            shapes.append((h, w))
            if st[0] == "crop":
                h, w = st[4] - st[2], st[3] - st[1]
            elif st[1] in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
                h, w = w, h
        x0, y0, x1, y1 = box
        turns = []
        for st, (H, W) in zip(reversed(self.steps), reversed(shapes)):
            if st[0] == "crop":
                x0, y0, x1, y1 = x0 + st[1], y0 + st[2], x1 + st[1], y1 + st[2]
            else:
                turns.insert(0, st[1])
                if st[1] == cv2.ROTATE_90_CLOCKWISE:
                    x0, y0, x1, y1 = y0, H - x1, y1, H - x0
                elif st[1] == cv2.ROTATE_180:
                    x0, y0, x1, y1 = W - x1, H - y1, W - x0, H - y0
                else:
                    x0, y0, x1, y1 = W - y1, x0, W - y0, x1
        return (x0, y0, x1, y1), turns

    def _one(self, box, f):
        (x0, y0, x1, y1), turns = self._back(box)
        W, H = (x1 - x0) * f, (y1 - y0) * f
        kf = self.k * f                                           # page mm -> fine px
        ids = np.full((H, W), -1, np.int32)
        mx0, my0, mx1, my1 = x0 / self.k, y0 / self.k, x1 / self.k, y1 / self.k
        fills = self.vec["fills"]
        present = set()
        for i, (a, b, c, d) in enumerate(self.boxes):
            if c < mx0 or a > mx1 or d < my0 or b > my1 or i in self.hidden:
                continue
            polys = [np.round((np.asarray(q, float) * kf - 0.5 - (x0 * f, y0 * f)) * 16).astype(np.int32).reshape(-1, 1, 2)
                     for q in fills[i]["contours"]]
            one = np.zeros((H, W), np.uint8)
            cv2.fillPoly(one, polys, 1, cv2.LINE_8, 4)
            for shape in fills[i].get("clip") or []:              # what the PDF clips it to
                cm = np.zeros((H, W), np.uint8)
                cv2.fillPoly(cm, [np.round((np.asarray(q, float) * kf - 0.5 - (x0 * f, y0 * f)) * 16).astype(np.int32)
                                  .reshape(-1, 1, 2) for q in shape], 1, cv2.LINE_8, 4)
                one &= cm
            ids[one > 0] = i
            present.add(i)
        reg = np.isin(ids, list(self.idx))
        if reg.any() and self.seen:
            render = self._render(x0, y0, W, H, f)
            if render is not None and render.shape[:2] == (H, W):
                lab = cv2.cvtColor(render, cv2.COLOR_BGR2LAB).astype(np.float32)
                mine = [self.cols[i] for i in present & self.idx]
                others = [self.cols[i] for i in present - self.idx] + [_lab([(255, 255, 255)])[0]]
                near = np.zeros((H, W), bool)
                for c in mine:
                    gap = min(np.linalg.norm(c - o) for o in others)
                    near |= np.linalg.norm(lab - c, axis=2) <= max(8.0, min(30.0, 0.5 * gap))
                reg &= near
        for t in turns:
            reg = cv2.rotate(reg.astype(np.uint8), t) > 0
        return reg

    def _render(self, x0, y0, W, H, f):
        import os
        key = (str(self.pdf), os.path.getmtime(self.pdf), self.page, self.k, x0, y0, W, H, f)
        if key in _RENDERS:
            return _RENDERS[key]
        img = self._render_now(x0, y0, W, H, f)
        if img is not None:
            _RENDERS[key] = img
            while sum(a.nbytes for a in _RENDERS.values()) > 300_000_000 and len(_RENDERS) > 1:
                _RENDERS.pop(next(iter(_RENDERS)))                # the oldest first
        return img

    def _render_now(self, x0, y0, W, H, f):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "r"
            try:
                subprocess.run(["pdftocairo", "-png", "-singlefile", "-r", str(self.k * 25.4 * f),
                                "-f", str(self.page), "-l", str(self.page), "-x", str(x0 * f), "-y", str(y0 * f),
                                "-W", str(W), "-H", str(H), str(self.pdf), str(out)],
                               check=True, capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                return None
            return cv2.imread(str(out) + ".png", cv2.IMREAD_COLOR)

    def __call__(self, boxes):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as ex:
            return list(ex.map(lambda b: self._one(b[:4], b[4]), boxes))


def fill_map(vec, size, render=None):
    """Which fill is on top at every pixel of the page's render (size = (w, h) px): an index into
    vec["fills"], -1 for none. Fills are painted in order, so later ones (white too) cover earlier.
    render (the page as drawn, BGR): checked against it, so a fill that doesn't really show (clipped,
    transparent: PDFs have many ways) is left out rather than hiding what's under it."""
    w, h = size
    kx, ky = page_scale(vec, w, h)
    fills = vec.get("fills") or []
    masks = []
    for f in fills:                                  # each fill painted only within its own box (fast)
        pts = [np.asarray(c, float) * (kx, ky) for c in f["contours"]]
        allp = np.vstack(pts)
        bx0, by0 = np.floor(allp.min(axis=0)).astype(int) - 1
        bx1, by1 = np.ceil(allp.max(axis=0)).astype(int) + 2
        bx0, by0, bx1, by1 = max(bx0, 0), max(by0, 0), min(bx1, w), min(by1, h)
        if bx1 <= bx0 or by1 <= by0:
            masks.append(np.zeros(0, np.int64))
            continue
        one = np.zeros((by1 - by0, bx1 - bx0), np.uint8)
        polys = [np.round((q - 0.5 - (bx0, by0)) * 16).astype(np.int32).reshape(-1, 1, 2) for q in pts]   # px centres
        cv2.fillPoly(one, polys, 1, cv2.LINE_8, 4)
        for shape in f.get("clip") or []:            # what the PDF clips it to
            cm = np.zeros_like(one)
            cv2.fillPoly(cm, [np.round((np.asarray(q, float) * (kx, ky) - 0.5 - (bx0, by0)) * 16).astype(np.int32)
                              .reshape(-1, 1, 2) for q in shape], 1, cv2.LINE_8, 4)
            one &= cm
        yy, xx = np.nonzero(one)
        masks.append((yy + by0) * w + (xx + bx0))
    # a fill shows if a fair share of its own area on the page really is its colour (judged on its
    # whole area, not just where it's on top, so one hidden fill can't take a real one with it)
    hidden = set()
    if render is not None and render.ndim == 3 and render.shape[:2] == (h, w):
        lab = cv2.cvtColor(render, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
        for i, (f, m) in enumerate(zip(fills, masks)):
            if len(m) < 30:
                continue
            core = m[:: max(1, len(m) // 4000)]
            # its colour, or its colour blended with the paper (a thin shape's pixels are partly paper)
            c = _lab([hex_to_bgr(f["color"])])[0]
            wh = _lab([(255, 255, 255)])[0]
            v = c - wh
            q = lab[core] - wh
            t = np.clip(q @ v / max(float(v @ v), 1e-6), 0.0, 1.0)
            near = (np.linalg.norm(q - t[:, None] * v, axis=1) <= 22) & (t > 0.3 if np.linalg.norm(v) > 30 else True)
            if near.mean() < 0.2:
                hidden.add(i)                   # it doesn't really show (clipped, transparent...)
    vec["_hidden"] = hidden
    out = np.full(h * w, -1, np.int32)
    for i, m in enumerate(masks):
        if i not in hidden:
            out[m] = i
    return out.reshape(h, w)


INFILL = ("lines", "grid", "concentric", "waves", "zigzag", "dots")      # how a PDF pen fills its filled shapes (ink.infill.pattern)


def _fill_matches(vec, picks, tol):
    """Fills whose colour is one of the picked ones (within tol, at least a hair) -> (fill indices, picks matched)."""
    want = {h.lower(): _lab([hex_to_bgr(h)])[0] for h in picks}
    idx, used = [], set()
    for i, f in enumerate(vec.get("fills") or []):
        c = _lab([hex_to_bgr(f["color"])])[0]
        for h, wl in want.items():
            if float(np.linalg.norm(c - wl)) <= max(2.5, min(float(tol), 6.0)):
                idx.append(i)
                used.add(h)
    return idx, used


def vec_colour(vec, picks=None):
    """The pen's colour unless one is set: all the lines, a dark pen; only some colours, the commonest of those."""
    if not picks:
        return INK_DARK
    keep = _matching(vec, picks)
    cs = [c for c, k in zip(vec["colors"], keep) if k]
    return max(set(cs), key=cs.count) if cs else INK_DARK


def clip_rect(q, w, h):
    """A polyline cut to the rectangle 0..w, 0..h -> the pieces inside."""
    out, cur = [], []
    for a, b in zip(q[:-1], q[1:]):
        d = b - a
        t0, t1 = 0.0, 1.0
        ok = True
        for pp, qq in ((-d[0], a[0]), (d[0], w - a[0]), (-d[1], a[1]), (d[1], h - a[1])):
            if abs(pp) < 1e-12:
                if qq < 0:
                    ok = False
                    break
                continue
            r = qq / pp
            if pp < 0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
        if not ok or t0 > t1:
            if len(cur) >= 2:
                out.append(np.array(cur))
            cur = []
            continue
        p0, p1 = a + t0 * d, a + t1 * d
        if cur and np.hypot(*(np.array(cur[-1]) - p0)) < 1e-9:
            cur.append(p1)
        else:
            if len(cur) >= 2:
                out.append(np.array(cur))
            cur = [p0, p1]
    if len(cur) >= 2:
        out.append(np.array(cur))
    return out


def area_cut(paths, area, step=0.5):
    """Polylines (mm) kept to inside an area {x, y, w, h}, or (outside: true) to outside it."""
    x0, y0 = float(area["x"]), float(area["y"])
    w, h = float(area["w"]), float(area["h"])
    out = []
    for q in paths:
        if not area.get("outside"):
            out += [c + (x0, y0) for c in clip_rect(q - (x0, y0), w, h)]
            continue
        # outside: walk it in short steps and keep the runs that aren't in the box
        d = np.r_[0, np.cumsum(np.hypot(*np.diff(q, axis=0).T))]
        t = np.unique(np.r_[np.arange(0, d[-1], step), d])
        pts = np.column_stack([np.interp(t, d, q[:, 0]), np.interp(t, d, q[:, 1])])
        ins = (pts[:, 0] > x0) & (pts[:, 0] < x0 + w) & (pts[:, 1] > y0) & (pts[:, 1] < y0 + h)
        run = []
        for pt, i in zip(pts, ins):
            if i:
                if len(run) >= 2:
                    out.append(np.array(run))
                run = []
            else:
                run.append(pt)
        if len(run) >= 2:
            out.append(np.array(run))
    return out


def place_vector(vec, picks, tol, size0, crop, trimmed, rot, crop2, shaped, final, p):
    """The page's lines, through what was done to the picture (trim, quarter turns, cover's crop,
    stretch) and put in the job's box the way build_paths puts the picture -> polylines in mm."""
    w0, h0 = size0
    kx, ky = page_scale(vec, w0, h0)                     # page mm -> render px
    th, tw = trimmed                                     # size after trimming, before turning
    ch, cw = shaped                                      # size after turning and cropping
    fh, fw = final                                       # size of the picture as drawn (after any stretch)
    sx, sy = fw / cw, fh / ch                            # stretch
    aw, ah = float(p["width"]) - 2 * float(p["margin"]), float(p["height"]) - 2 * float(p["margin"])
    s = min(aw / fw, ah / fh)
    ox, oy = float(p["margin"]) + (aw - fw * s) / 2, float(p["margin"]) + (ah - fh * s) / 2
    out = []
    for q, keep in zip(vec["paths"], _matching(vec, picks, tol)):
        if not keep:
            continue
        x = q[:, 0] * kx - crop[0]
        y = q[:, 1] * ky - crop[1]
        if rot == 90:
            x, y = th - y, x
        elif rot == 180:
            x, y = tw - x, th - y
        elif rot == 270:
            x, y = y, tw - x
        pts = np.column_stack([x - crop2[0], y - crop2[1]])
        pieces = clip_rect(pts, cw, ch) if (crop2 != (0, 0) or (cw, ch) != ((th, tw) if rot in (90, 270) else (tw, th))) else [pts]
        for q2 in pieces:
            out.append(np.column_stack([q2[:, 0] * sx * s + ox, q2[:, 1] * sy * s + oy]))
    return ig.order_paths([q for q in out if ig.path_length(q) > 0.05])


# ------------------------------------------------------------------ inks
def resolve_inks(p):
    """The job's inks, filled in: every ink gets a source, and colour inks exist for 0..colors-1.
    Each keeps its place in the job's list as "_i" (inks that can't be drawn are left out)."""
    colors = max(1, min(MAX_COLOURS, int(p.get("colors") or 1)))
    inks = [dict(i, _i=k) for k, i in enumerate(p.get("inks") or [])]
    if not inks:
        inks = [{"source": "all", "_i": 0}] if colors == 1 else [{"source": k, "_i": k} for k in range(colors)]
    out = []
    for ink in inks:
        src = ink.get("source", "all")
        if src == "vector":                  # a PDF page's own lines (picks, if any: only those colours)
            ink["picks"] = [h for h in (ink.get("picks") or []) if isinstance(h, str) and len(h.lstrip("#")) == 6]
        elif src == "pick":
            picks = [h for h in (ink.get("picks") or []) if isinstance(h, str) and len(h.lstrip("#")) == 6]
            if not picks and not ink.get("invert"):
                continue                     # nothing picked yet: nothing to draw
            ink["picks"] = picks
            ink["invert"] = bool(ink.get("invert"))
        elif src != "all":
            try:
                src = int(src)
            except (TypeError, ValueError):
                src = "all"
            if not 0 <= src < colors:
                continue                     # a colour that no longer exists (fewer colours now)
        ink["source"] = src
        out.append(ink)
    return out or [{"source": "all", "_i": 0}], colors


def content_box(img, pad=0.01):
    """(x0, y0, x1, y1) in pixels: the part of the picture with something on it, plus a small pad.
    The background is the colour around the edge; specks of a few pixels don't count."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = g.shape[:2]
    bg = float(np.median(np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])))
    ink = (np.abs(g.astype(np.int16) - bg) > 48).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    keep = [i for i in range(1, n) if st[i, cv2.CC_STAT_AREA] > 6]
    if not keep:
        return [0, 0, w, h]
    x0 = min(st[i, 0] for i in keep)
    y0 = min(st[i, 1] for i in keep)
    x1 = max(st[i, 0] + st[i, 2] for i in keep)
    y1 = max(st[i, 1] + st[i, 3] for i in keep)
    m = int(round(pad * max(w, h)))
    return [int(max(0, x0 - m)), int(max(0, y0 - m)), int(min(w, x1 + m)), int(min(h, y1 + m))]


# Lines for a pen are kept on disk, keyed by the exact picture they were made from and every setting
# that shapes them: the editor regenerates on any change (a pen's name or colour, the paper, a second
# pen), and most changes leave most pens' lines as they were. On disk, not in memory, so that both
# worker processes share it. Only the last PATH_CACHE_KEEP sets are kept.
PATH_CACHE = Path(os.environ.get("POLARPLOT_CACHE", DATA_DIR / "cache" / "paths"))
PATH_CACHE_KEEP = 64


def cached_paths(gray, **kw):
    """ig.build_paths(gray, **kw), remembered."""
    if kw.get("fine") is not None:                   # a PDF's fills, rendered on demand: not a plain value
        return ig.build_paths(gray, **kw)
    if kw.get("mode") != "radial":
        kw = dict(kw, center_mm=None)                # only radial uses it; it moves with the paper
    h = hashlib.blake2b(digest_size=20)
    h.update(repr((ig.PATHS_VERSION, gray.shape, str(gray.dtype), sorted(kw.items()))).encode())
    h.update(np.ascontiguousarray(gray).tobytes())
    f = PATH_CACHE / (h.hexdigest() + ".pkl")
    try:
        with open(f, "rb") as fh:
            out = pickle.load(fh)
        os.utime(f)
        return out
    except (OSError, EOFError, pickle.UnpicklingError, ValueError):
        pass
    out = ig.build_paths(gray, **kw)
    try:
        PATH_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".%d.tmp" % os.getpid())
        with open(tmp, "wb") as fh:
            pickle.dump(out, fh, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, f)
        old = sorted(PATH_CACHE.glob("*.pkl"), key=lambda q: q.stat().st_mtime)
        for q in old[:-PATH_CACHE_KEEP]:
            q.unlink(missing_ok=True)
    except OSError:
        pass                                         # a cache: never worth failing a drawing over
    return out


def cut_out(image_path, img):
    """The picture with everything but its subject faded to white (hub/cutout.py)."""
    from hub import cutout                          # only loaded (and the model fetched) when asked for
    return cutout.on_paper(img, cutout.cached_mask(image_path, img))


def subject_info(image_path):
    """The picture with its subject cut out: what Trim will keep of it (content_box), and its main
    colours (palette_of), for picking colours from the subject alone."""
    img = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("image not found")
    if img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    cut = cut_out(image_path, img)
    return {"trim": content_box(cut), "colours": palette_of(cut)}


def subject_png(image_path):
    """The cut-out picture as PNG bytes (to pick colours from)."""
    img = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("image not found")
    if img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    return cv2.imencode(".png", cut_out(image_path, img))[1].tobytes()


def stretch_to(gray, w_mm, h_mm):
    """Resample a picture to the w:h shape, keeping about the same number of pixels (so line
    detail and the time taken don't change)."""
    if w_mm <= 0 or h_mm <= 0:
        return gray
    h, w = gray.shape[:2]
    ar = w_mm / h_mm
    if abs(ar - w / h) < 1e-3:
        return gray
    area = w * h
    nh = max(1, int(round((area / ar) ** 0.5)))
    nw = max(1, int(round(nh * ar)))
    return cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA if nw * nh <= area else cv2.INTER_CUBIC)


def _num(v, default):
    return default if v in (None, "") else float(v)


def generate(image_path, params, center_mm):
    """-> (G-code text, info). params as DEFAULT_PARAMS; center_mm = the fixed motor for radial mode,
    in drawing coordinates. info: {"palette": picture colours (hex), "pens": [{color, width, name}]}."""
    p = dict(DEFAULT_PARAMS)
    p.update({k: v for k, v in params.items() if k in DEFAULT_PARAMS})
    img = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("image not found")
    if img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    if p.get("cutout"):                              # only the subject: the rest of the photo becomes paper
        img = cut_out(image_path, img)
    vec = load_vector(image_path)                    # a PDF page's own lines, if it was one
    h0, w0 = img.shape[:2]
    img0 = img
    crop = (0, 0)
    steps = []                                       # what's done to the picture, so maps of it can follow
    if p.get("trim"):                                # only the drawn part: leave the blank border out
        x0, y0, x1, y1 = content_box(img)
        img = np.ascontiguousarray(img[y0:y1, x0:x1])
        crop = (x0, y0)
        steps.append(("crop", x0, y0, x1, y1))
    rot = int(p.get("rotate") or 0) % 360           # clockwise, in quarter turns
    trimmed = img.shape[:2]
    if rot in ROTATIONS:
        img = cv2.rotate(img, ROTATIONS[rot])
        steps.append(("rot", ROTATIONS[rot]))
    # "cover": only the part of the (turned) picture that shows in the box, as fractions [x0, y0, x1, y1]
    crop2 = (0, 0)
    c = p.get("crop")
    if isinstance(c, (list, tuple)) and len(c) == 4:
        hh, ww = img.shape[:2]
        x0, y0 = int(round(max(0.0, c[0]) * ww)), int(round(max(0.0, c[1]) * hh))
        x1, y1 = int(round(min(1.0, c[2]) * ww)), int(round(min(1.0, c[3]) * hh))
        if x1 - x0 >= 2 and y1 - y0 >= 2:
            img = np.ascontiguousarray(img[y0:y1, x0:x1])
            crop2 = (x0, y0)
            steps.append(("crop", x0, y0, x1, y1))

    def follow(a):
        """A map of the original picture, put through what was done to the picture."""
        for st in steps:
            a = np.ascontiguousarray(a[st[2]:st[4], st[1]:st[3]]) if st[0] == "crop" else cv2.rotate(a, st[1])
        return a
    shaped = img.shape[:2]
    inks, colors = resolve_inks(p)
    palette, layers = [], []
    if any(isinstance(i["source"], int) for i in inks):     # pens that draw a colour of the picture
        colour_inks = sorted((i for i in inks if isinstance(i["source"], int)), key=lambda i: i["source"])
        chosen = [i.get("color") for i in colour_inks]
        match = bool(p.get("match_pens")) and len(chosen) == colors and all(chosen)
        import os
        key = (str(image_path), os.path.getmtime(image_path), rot, bool(p.get("trim")))
        palette, layers = separate_cached(key, img, colors, chosen if match else None)
    picked, claimed = {}, None                      # ink -> its grey map; everything picked by any pen
    inverse = []                                    # inverted pens and what they picked
    fines = {}                                      # ink -> its areas worked out finely (a PDF's fills), for colouring in
    fmap = None
    for ink in inks:
        if ink["source"] == "pick" and not ink["picks"]:
            inverse.append((ink, np.zeros(img.shape[:2], bool)))   # inverted, nothing picked: every colour
        elif ink["source"] == "pick":
            tol, exact = _num(ink.get("tol"), 25.0), bool(ink.get("exact"))
            # a PDF page: a picked colour that's one of its fills takes exactly the areas filled with it
            # (top-most fill: white or other colours painted over it are left out); others are read off the picture
            idx, used = _fill_matches(vec, ink["picks"], tol) if vec and vec.get("fills") else ([], set())
            rest = [h for h in ink["picks"] if h.lower() not in used]
            m = np.zeros(img.shape[:2], bool)
            g = np.full(img.shape[:2], 255, np.uint8)
            if idx:
                if fmap is None:
                    fmap = follow(fill_map(vec, (w0, h0), img0 if img0.ndim == 3 else None))
                m = np.isin(fmap, idx)
                g = np.where(m, 0, 255).astype(np.uint8)
            g2 = None
            if rest:
                g2, m2 = pick_layer(img, rest, tol, exact)
                g, m = np.minimum(g, g2), m | m2
            picked[ink["_i"]] = g
            src_pdf = pdf_of(image_path) if idx and (ink.get("mode") or p["mode"]) in ig.FILL_MODES else None
            if src_pdf and not p.get("stretch"):
                ff = FineFills(src_pdf[0], src_pdf[1], vec, (w0, h0), idx, list(steps))
                fines[ink["_i"]] = ff if g2 is None else (
                    lambda boxes, ff=ff, g2=g2: [a | ig._upsample(g2, b[:4], b[4]) for a, b in zip(ff(boxes), boxes)])
            if ink["invert"]:
                inverse.append((ink, m))
                fines.pop(ink["_i"], None)
                continue
            claimed = m if claimed is None else claimed | m
    # inverted pens: the picture's other colours, the ones their picks don't take, solid; never the
    # paper. Not counted as picked: whole-picture pens still draw there
    if inverse:
        lab = cv2.cvtColor(img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR),
                           cv2.COLOR_BGR2LAB).astype(np.float32).reshape(-1, 3)
        inked = ((np.linalg.norm(lab - paper_of(lab), axis=1) > INKED)
                 & (np.linalg.norm(lab - PAPER_LAB, axis=1) > INKED)).reshape(img.shape[:2])
        for ink, own in inverse:
            # a hair round the picked colours stays clear too: their soft edges aren't another colour
            near = cv2.dilate(own.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
            rest = cv2.morphologyEx((inked & ~near).astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) > 0
            picked[ink["_i"]] = np.where(rest, 0, 255).astype(np.uint8)
    # the PDF's own lines with infill: its filled shapes in the pen's colours (all but white, if it has none),
    # to be coloured in inside the outlines it draws
    for ink in inks:
        inf = ink.get("infill") if isinstance(ink.get("infill"), dict) else None
        if ink["source"] != "vector" or not inf or inf.get("pattern") not in INFILL or not (vec and vec.get("fills")):
            continue
        if ink.get("picks"):
            idx, _ = _fill_matches(vec, ink["picks"], _num(ink.get("tol"), 25.0))
        else:
            white = _lab([(255, 255, 255)])[0]
            idx = [i for i, f in enumerate(vec["fills"]) if np.linalg.norm(_lab([hex_to_bgr(f["color"])])[0] - white) > 8]
        if not idx:
            continue
        if fmap is None:
            fmap = follow(fill_map(vec, (w0, h0), img0 if img0.ndim == 3 else None))
        picked[ink["_i"]] = np.where(np.isin(fmap, idx), 0, 255).astype(np.uint8)
        src_pdf = pdf_of(image_path)
        if src_pdf and not p.get("stretch"):
            # the shapes themselves, as clipped (seen=False): the pen's outline round them is their edge
            fines[ink["_i"]] = FineFills(src_pdf[0], src_pdf[1], vec, (w0, h0), idx, list(steps), seen=False)
    gray_img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    whole = ig.prepare_gray(gray_img, bool(p["contrast"]), bool(p["invert"]))
    # handwriting traces strokes, not tones: a contrast boost works on tiles and, on a mostly blank
    # page, stretches the paper's shading until thin strokes drop below the ink threshold
    plain = ig.prepare_gray(gray_img, False, bool(p["invert"]))
    # whole-picture pens leave out what other pens picked (unless told not to)
    grow = cv2.dilate(claimed.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0 if claimed is not None else None
    whole_rest, plain_rest = whole, plain
    if grow is not None:
        whole_rest, plain_rest = whole.copy(), plain.copy()
        whole_rest[grow] = 255
        plain_rest[grow] = 255
    if p.get("stretch"):                            # fill the box: resample the picture to its shape
        bw = float(p["width"]) - 2 * float(p["margin"])
        bh = float(p["height"]) - 2 * float(p["margin"])
        whole, whole_rest = stretch_to(whole, bw, bh), stretch_to(whole_rest, bw, bh)
        plain, plain_rest = stretch_to(plain, bw, bh), stretch_to(plain_rest, bw, bh)
        layers = [stretch_to(g, bw, bh) for g in layers]
        picked = {k: stretch_to(g, bw, bh) for k, g in picked.items()}

    pens, chunks = [], []
    for ink in inks:
        src = ink["source"]
        mode = ink.get("mode") or p["mode"]
        if src == "vector":
            if not vec:
                continue
            gray, color = picked.get(ink["_i"]), ink.get("color") or vec_colour(vec, ink.get("picks"))
        elif src == "all":
            keep_all = ink.get("skip_picked") is False
            if mode == "centreline":
                gray = plain if keep_all else plain_rest
            else:
                gray = whole if keep_all else whole_rest
            color = ink.get("color") or INK_DARK
        elif src == "pick":
            gray, color = picked[ink["_i"]], ink.get("color") or (INK_DARK if ink["invert"] else ink["picks"][0])
        else:
            if src >= len(layers):
                continue
            gray, color = layers[src], ink.get("color") or palette[src]
        own_width = ink.get("width") not in (None, "")
        # a named pen's preset (the hub puts its current profile on the ink): it decides the pen's
        # width, bleed and speed, and how lines may be laid (gap, crossing, direction, drying time)
        prof = ink.get("profile") if isinstance(ink.get("profile"), dict) else None
        if prof:
            width, bleed = _num(prof.get("width"), 0.4), _num(prof.get("bleed"), 0.0)
            speed = _num(ink.get("speed"), _num(prof.get("speed"), float(p["speed"])))
        else:
            kind = PEN_TYPES.get(ink.get("type") or "", {})
            width = _num(ink.get("width"), kind.get("width", float(p["pen"])))
            bleed = _num(ink.get("bleed"), kind.get("bleed", 0.0))
            speed = _num(ink.get("speed"), float(p["speed"]))
        # the paper type it'll be printed on: ink spreads more or less than on printer paper, dries slower or faster
        med = p.get("media") if isinstance(p.get("media"), dict) else {}
        bleed *= float(med.get("bleed", 1.0))
        line_w = pen_line_width(width, bleed, speed)     # what it leaves on paper: spacing follows this
        # spacing: the ink's own, else the job's - unless this pen has its own width (then auto from it)
        spacing = ink.get("spacing")
        if spacing in (None, "") and not own_width and not prof:
            spacing = p["spacing"]
        hatch_layers = int(_num(ink.get("layers"), p["layers"]))
        one_way = interleave = False
        if prof:
            # keep at least `gap` of clear paper between neighbouring lines
            gap = _num(prof.get("gap"), 0.0)
            if gap > 0 and mode in ("hatch", "both", "halftone", "fuzz", "radial"):
                auto = line_w * (4 if mode == "halftone" else 2)
                spacing = max(float(spacing) if spacing not in (None, "") else auto, line_w + gap)
            if prof.get("cross") is False:
                hatch_layers = 1                         # wet ink: no second layer across the first
            one_way = bool(prof.get("one_way"))
            interleave = _num(prof.get("dry"), 0.0) * float(med.get("dry", 1.0)) > 0
        # colour layers hatch at different angles so their lines don't coincide; the whole picture at 0
        angle = _num(ink.get("angle"), (src * 30) % 90 if isinstance(src, int) else
                     (ink["_i"] * 30) % 90 if src == "pick" else 0.0)
        thr = ink.get("threshold") if ink.get("threshold") not in (None, "") else p.get("threshold")
        # colouring in: where the colour stops (auto: inside the edge for neat and contour, over it for a scribble)
        em = ink.get("edge_mode") or "auto"
        edge = (None if em == "auto" else -line_w / 2 if em == "inside" else 0.0 if em == "on"
                else _num(ink.get("edge_mm"), 1.0))
        # only in (or outside) an area of the drawing: {x, y, w, h (mm, the job's box), outside}
        area = ink.get("area") if isinstance(ink.get("area"), dict) and float(ink["area"].get("w") or 0) > 0 else None
        if area and gray is not None:
            gh, gw = gray.shape[:2]
            aw, ah = float(p["width"]) - 2 * float(p["margin"]), float(p["height"]) - 2 * float(p["margin"])
            sc = min(aw / gw, ah / gh)
            ox, oy = float(p["margin"]) + (aw - gw * sc) / 2, float(p["margin"]) + (ah - gh * sc) / 2
            x0, y0 = int(round((float(area["x"]) - ox) / sc)), int(round((float(area["y"]) - oy) / sc))
            x1, y1 = int(round((float(area["x"]) + float(area["w"]) - ox) / sc)), int(round((float(area["y"]) + float(area["h"]) - oy) / sc))
            inside = np.zeros(gray.shape[:2], bool)
            inside[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = True
            gray = gray.copy()
            gray[inside if area.get("outside") else ~inside] = 255
        if src == "vector":                             # the PDF's own lines, put where the picture is
            paths = place_vector(vec, ink.get("picks"), _num(ink.get("tol"), 25.0), (w0, h0), crop, trimmed, rot,
                                 crop2, shaped, whole.shape[:2], p)
            if area:
                paths = area_cut(paths, area)
            xf = {}
            if gray is not None:                        # infill: coloured in neatly inside its outlines, first
                inf = ink["infill"]
                pct = max(5.0, min(100.0, _num(inf.get("pct"), 100.0))) / 100.0
                pat = inf["pattern"]
                solid = pct >= 0.999
                # spacing: rows touching at 100%; a grid's rows are twice as far apart each way; dots
                # sit a little further apart than a row (a tap's ink is round)
                sp = line_w * 0.85 / pct * (2.0 if pat == "grid" else 1.15 if pat == "dots" else 1.0)
                fmode = "contour_fill" if pat == "concentric" else "neat"
                fill, _ = ig.build_paths(
                    gray, width=float(p["width"]), height=float(p["height"]), mode=fmode, margin=float(p["margin"]),
                    pen=line_w, spacing=sp,
                    angle=_num(ink.get("angle"), 0.0), one_way=one_way, interleave=interleave,
                    # the outline (on the shape's edge) already covers half a line inside it. Solid: a
                    # pass round the inside of that, the rows, then a line through whatever's still bare
                    # (a narrow tip, a corner) even if its ink spills over the edge a little. Lighter:
                    # just the pattern, inside the outline
                    edge=-0.5 * line_w, thin="cover" if solid else "skip", fine=fines.get(ink["_i"]),
                    auto_angle=ink.get("angle") in (None, "") and pat == "lines",
                    fill_outline=solid and pat not in ("dots",), cross=pat == "grid",
                    fill_pattern=pat if pat in ("waves", "zigzag", "dots") else "lines", edge_drawn=True)
                paths = fill + paths
        else:
            paths, xf = cached_paths(
                gray, width=float(p["width"]), height=float(p["height"]), mode=mode, margin=float(p["margin"]),
                pen=line_w, levels=int(_num(ink.get("levels"), p["levels"])), layers=hatch_layers,
                spacing=float(spacing) if spacing not in (None, "") else None, blur=_num(ink.get("blur"), float(p["blur"])),
                simplify=_num(ink.get("simplify"), float(p["simplify"])), min_len=_num(ink.get("min_len"), float(p["min_len"])),
                threshold=float(thr) / 100.0 if thr not in (None, "") else None,
                amplitude=float(ink["amplitude"]) if ink.get("amplitude") not in (None, "") else
                (float(p["amplitude"]) if p["amplitude"] not in (None, "") else None),
                center_mm=tuple(center_mm) if center_mm else None, angle=angle, one_way=one_way, interleave=interleave,
                edge=edge, thin=ink.get("thin") or "line", fine=fines.get(ink["_i"]) if src == "pick" else None,
                auto_angle=ink.get("angle") in (None, ""),
                join=_num(ink.get("join"), None) if ink.get("join") not in (None, "") else None)
        if not paths:
            continue
        key = (color.lower(), round(width, 2), ink.get("type") or "")
        tool = next((t for t, pen in enumerate(pens)
                     if (pen["color"].lower(), round(pen["width"], 2), pen.get("type", "")) == key), None)
        if tool is None:
            tool = len(pens)
            pens.append({"color": color.lower(), "width": round(width, 2), "name": (ink.get("name") or "").strip(),
                         "type": ink.get("type") or "", "line": round(line_w, 2),
                         **({"label": prof.get("label") or ""} if prof else {}),
                         **({"dot": round(_num(prof.get("dot"), 0.0) * float(med.get("bleed", 1.0)), 2)}
                            if prof and _num(prof.get("dot"), 0.0) else {})})
        elif not pens[tool]["name"] and ink.get("name"):
            pens[tool]["name"] = ink["name"].strip()
        chunks.append((tool, paths, ink["_i"], xf.get("stroke_mm"), speed))

    speed, travel = float(p["speed"]), float(p["travel_speed"])       # mm/s
    # lines, shapes and lettering drawn on top of the picture (hub/drawing.py), in the picture's own
    # mm (they move with it): one more pass, with its own pen, after the picture's
    drawn = None
    doc = p.get("drawing")
    if isinstance(doc, dict) and doc.get("shapes"):
        from hub import drawing as dw
        dpaths, boxes, hints, dpen, dspeed = dw.doc_paths(doc, {"draw": speed, "travel": travel})
        drawn = {"boxes": boxes, "hints": hints}
        if dpaths:
            key = (dpen["color"], round(dpen["width"], 2), dpen["type"])
            tool = next((t for t, q in enumerate(pens) if (q["color"].lower(), round(q["width"], 2), q.get("type", "")) == key), None)
            if tool is None:
                tool = len(pens)
                pens.append(dpen)
            chunks.append((tool, dpaths, "drawing", None, dspeed))
    multi = len(pens) > 1
    out = ["G90", "M5"]
    ranges, n = [], 0           # [ink index, first stroke, end, stroke width (mm) if measured]: one pen alone
    for tool, paths, ink_i, stroke_mm, ink_speed in chunks:
        if multi:
            out.append(f"M6 T{tool}")
        body = ig.program_ops(paths, ink_speed, travel)[2:-2]           # without the G90/M5 head and the return home
        out += [ig.op_text(o) for o in body]
        k = sum(1 for q in paths if len(q) >= 2)                   # one stroke per path (see program_ops)
        ranges.append([ink_i, n, n + k, round(stroke_mm, 2) if stroke_mm else None])
        n += k
    out += [ig.op_text(o) for o in ig.program_ops([], speed, travel)[2:]]   # home, pen up
    if not pens:
        pens = [{"color": INK_DARK, "width": round(float(p["pen"]), 2), "name": ""}]
    return "\n".join(out), {"palette": palette, "pens": pens, "inks": ranges, "drawing": drawn}
