"""Printed documents -> pages the hub can turn into jobs. Runs in a worker process.

What arrives depends on the device that printed:
- PDF (Linux, Android, Windows): pages without photos keep their real lines (text and line art plot
  as strokes); pages with embedded images are rendered and go through the image pipeline.
- PWG raster (IPP Everywhere) and Apple raster (URF, iPhones and Macs): page bitmaps.
- JPEG / PNG: one bitmap.
- SVG: converted to a one-page PDF (rsvg-convert) and read like one, so its lines stay lines.

A page is a dict: {"kind": "vector", "paths": [Nx2 mm arrays], "w": mm, "h": mm} or
{"kind": "raster", "gray": uint8 array, "w": mm or None, "h": mm or None}.
"""
import math
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np

MAX_PAGES = 20
CURVE_STEP_MM = 0.5            # curves are cut into chords about this long
MIN_PATH_MM = 0.3              # shorter paths are dust


# ------------------------------------------------------------------ entry point
def convert(path, content_type):
    """-> list of pages (see module doc). Raises ValueError for documents it can't read."""
    path = Path(path)
    head = path.read_bytes()[:8]
    if head.startswith(b"%PDF") or content_type == "application/pdf":
        return pdf_pages(path)
    if content_type == "image/svg+xml" or is_svg(path.read_bytes()[:4096]):
        pdf = path.with_suffix(".svg.pdf")
        pdf.write_bytes(svg_to_pdf(path.read_bytes()))
        try:
            return pdf_pages(pdf)
        finally:
            pdf.unlink(missing_ok=True)
    if head.startswith(b"RaS2") or content_type == "image/pwg-raster":
        return [_raster(g, w, h) for g, w, h in read_pwg(path.read_bytes())]
    if head.startswith(b"UNIRAST") or content_type == "image/urf":
        return [_raster(g, w, h) for g, w, h in read_urf(path.read_bytes())]
    import cv2
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError(f"can't read a {content_type or 'document'} of that kind")
    return [_raster(img, None, None)]


def _raster(gray, w_mm, h_mm):
    return {"kind": "raster", "gray": gray, "w": w_mm, "h": h_mm}


# ------------------------------------------------------------------ SVG
def is_svg(head):
    """Whether these first bytes look like an SVG (possibly after an XML declaration, comments or a BOM)."""
    text = head[:4096].decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n")
    return text.startswith(("<?xml", "<svg", "<!--", "<!DOCTYPE svg")) and "<svg" in text


def svg_to_pdf(data):
    """SVG bytes -> one-page PDF bytes, at the SVG's own size (mm, in or px at 96/in, as it says).
    Read from stdin, so the SVG can't pull in files from the hub's disk by relative path."""
    try:
        r = subprocess.run(["rsvg-convert", "--format", "pdf"], input=data, capture_output=True, timeout=120)
    except FileNotFoundError:
        raise ValueError("SVGs need rsvg-convert on the hub computer (sudo apt install librsvg2-bin)")
    if r.returncode or not r.stdout.startswith(b"%PDF"):
        raise ValueError("couldn't read that SVG: " + (r.stderr.decode(errors="replace").strip()[:200] or "no output"))
    return r.stdout


# ------------------------------------------------------------------ PDF
def _run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=120).stdout.decode(errors="replace")


def pdf_pages(path):
    info = _run("pdfinfo", str(path))
    n = int(re.search(r"^Pages:\s+(\d+)", info, re.M).group(1))
    if n > MAX_PAGES:
        raise ValueError(f"that document has {n} pages: print at most {MAX_PAGES} at a time")
    with_images = set()
    for line in _run("pdfimages", "-list", str(path)).splitlines()[2:]:
        parts = line.split()
        if parts and parts[0].isdigit():
            with_images.add(int(parts[0]))
    pages = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(1, n + 1):
            if i in with_images:
                out = Path(tmp) / f"p{i}"
                _run("pdftoppm", "-r", "150", "-gray", "-png", "-singlefile", "-f", str(i), "-l", str(i),
                     str(path), str(out))
                import cv2
                gray = cv2.imread(str(out) + ".png", cv2.IMREAD_GRAYSCALE)
                h_px, w_px = gray.shape
                pages.append(_raster(gray, w_px / 150 * 25.4, h_px / 150 * 25.4))
            else:
                svg = Path(tmp) / f"p{i}.svg"
                _run("pdftocairo", "-svg", "-f", str(i), "-l", str(i), str(path), str(svg))
                pages.append(svg_page(svg))
    return pages


# ------------------------------------------------------------------ PDFs loaded in the job editor
PT_MM = 25.4 / 72.0


def pdf_info(path):
    """-> [{"n", "w", "h" (mm), "images": bool}] for every page (at most 200)."""
    info = _run("pdfinfo", "-f", "1", "-l", "200", str(path))
    sizes = {int(m.group(1)): (float(m.group(2)) * PT_MM, float(m.group(3)) * PT_MM)
             for m in re.finditer(r"^Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+)", info, re.M)}
    rot = {int(m.group(1)): int(m.group(2)) for m in re.finditer(r"^Page\s+(\d+) rot:\s+(\d+)", info, re.M)}
    if not sizes:                                         # one page: pdfinfo reports it without a number
        m = re.search(r"^Page size:\s+([\d.]+) x ([\d.]+)", info, re.M)
        sizes = {1: (float(m.group(1)) * PT_MM, float(m.group(2)) * PT_MM)} if m else {}
    with_images = set()
    for line in _run("pdfimages", "-list", str(path)).splitlines()[2:]:
        parts = line.split()
        if parts and parts[0].isdigit():
            with_images.add(int(parts[0]))
    out = []
    for n, (w, h) in sorted(sizes.items()):
        if rot.get(n, 0) % 180:
            w, h = h, w
        out.append({"n": n, "w": round(w, 1), "h": round(h, 1), "images": n in with_images})
    return out


def pdf_thumb(path, n, px=160):
    """PNG bytes: page n, about px on its longer side."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "t"
        _run("pdftoppm", "-png", "-singlefile", "-scale-to", str(px), "-f", str(n), "-l", str(n), str(path), str(out))
        return (Path(tmp) / "t.png").read_bytes()


def pdf_page(path, n, max_px=1200):
    """Page n, to edit as a picture: {"png": colour render (white paper), "w", "h": page mm,
    "paths": [Nx2 mm], "colors": [hex]} (the page's own lines, for drawing them exactly)."""
    pages = {p["n"]: p for p in pdf_info(path)}
    if n not in pages:
        raise ValueError(f"there's no page {n}")
    w, h = pages[n]["w"], pages[n]["h"]
    dpi = max(30, min(300, int(max_px / (max(w, h) / 25.4))))
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "p"
        _run("pdftoppm", "-r", str(dpi), "-png", "-singlefile", "-f", str(n), "-l", str(n), str(path), str(out))
        png = (Path(tmp) / "p.png").read_bytes()
    vec = pdf_vector(path, n)
    return {"png": png, "w": w, "h": h, "paths": vec["paths"], "colors": vec["colors"], "fills": vec["fills"],
            "v": VEC_VERSION}


def _white(c):
    return c is None or c.value is None or c.alpha == 0 or (c.red > 245 and c.green > 245 and c.blue > 245)


VEC_VERSION = 6               # 2: clipping is honoured (fills carry their clip, lines are cut to it)
                              # 3-6: text registered to the page as it really prints (per font)


def pdf_vector(path, n):
    """Page n's own lines and fills (svg_page), with its text put where the PDF really draws it."""
    with tempfile.TemporaryDirectory() as tmp:
        svg = Path(tmp) / "p.svg"
        _run("pdftocairo", "-svg", "-f", str(n), "-l", str(n), str(path), str(svg))
        vec = svg_page(svg)
        try:
            _register_text(vec, path, n, Path(tmp))
        except Exception:  # noqa
            pass                                 # as exported, then
    for f in vec["fills"]:
        f.pop("text", None)
        f.pop("el", None)
    vec.pop("text_paths", None)
    return vec


REG_PX_MM = 10.0                # registering text: px per mm


def _register_text(vec, path, n, tmp):
    """pdftocairo's SVG can place some text (Type 3 fonts) a hair off where the PDF prints it, growing
    across the page (0.3 mm or more at the far corner of an A2 page), and differently for each font:
    too much for colouring letters in. Find where each font's text really is in a render of the page,
    tile by tile, fit its correction (x, y -> a·x + b·y + c; just a shift if there's little of it) and
    move its letters to match."""
    import cv2
    fonts = {}
    for f in vec["fills"]:
        if f.get("text") and f["color"] != "#ffffff":
            fonts.setdefault(f["text"], []).append(f)
    if not fonts:
        return
    k = REG_PX_MM
    out = tmp / "r"
    _run("pdftocairo", "-png", "-singlefile", "-r", str(k * 25.4), "-f", str(n), "-l", str(n), str(path), str(out))
    page = cv2.imread(str(out) + ".png", cv2.IMREAD_COLOR)
    H, W = page.shape[:2]
    lab = cv2.cvtColor(page, cv2.COLOR_BGR2LAB).astype(np.float32)
    inks = {}

    def ink_of(hexc):
        """Where the page shows this colour (a letter's own colour: not another one's next to it)."""
        if hexc not in inks:
            bgr = np.uint8([[[int(hexc[5:7], 16), int(hexc[3:5], 16), int(hexc[1:3], 16)]]])
            c = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)[0, 0]
            inks[hexc] = (np.linalg.norm(lab - c, axis=2) < 60).astype(np.float32)
        return inks[hexc]
    T, R = int(40 * k), 8                             # 40 mm tiles, searched ±0.8 mm
    corner = np.array([[0, 0, 1], [vec["w"], 0, 1], [0, vec["h"], 1], [vec["w"], vec["h"], 1]], float)
    fits = {}
    for font, fl in fonts.items():
        colour = max({f["color"] for f in fl}, key=[f["color"] for f in fl].count)
        ink = ink_of(colour)
        fl = [f for f in fl if f["color"] == colour] or fl
        mine = np.zeros((H, W), np.uint8)
        for f in fl:
            cv2.fillPoly(mine, [np.round((np.asarray(c, float) * k - 0.5) * 16).astype(np.int32).reshape(-1, 1, 2)
                                for c in f["contours"]], 1, cv2.LINE_8, 4)
        ys, xs = np.nonzero(mine)
        if not len(xs):
            continue
        pts = []
        for y0 in range(max(R, ys.min() - 2), min(H - R, ys.max() + 1), T):
            for x0 in range(max(R, xs.min() - 2), min(W - R, xs.max() + 1), T):
                t = mine[y0:y0 + T, x0:x0 + T].astype(np.float32)
                th, tw = t.shape
                if t.sum() < 150 or y0 + th + R > H or x0 + tw + R > W:
                    continue
                # the shift that puts most of its letters on ink (other ink nearby doesn't count against it)
                m = cv2.matchTemplate(ink[y0 - R:y0 + th + R, x0 - R:x0 + tw + R], t, cv2.TM_CCORR)
                _, best, _, (dx, dy) = cv2.minMaxLoc(m)
                if best / t.sum() > 0.6 and best - np.median(m) > 0.05 * t.sum():
                    c = np.argwhere(t > 0).mean(axis=0)
                    pts.append(((x0 + c[1]) / k, (y0 + c[0]) / k, (dx - R) / k, (dy - R) / k))
        if not pts:
            continue
        a = np.array(pts)
        spread = np.ptp(a[:, :2], axis=0)
        if len(a) >= 6 and (spread > 100).all():
            A = np.column_stack([a[:, 0], a[:, 1], np.ones(len(a))])
            fx = np.linalg.lstsq(A, a[:, 2], rcond=None)[0]
            fy = np.linalg.lstsq(A, a[:, 3], rcond=None)[0]
        else:                                          # too little to fit a slope: the median shift
            fx = np.array([0.0, 0.0, np.median(a[:, 2])])
            fy = np.array([0.0, 0.0, np.median(a[:, 3])])
        worst = np.max(np.hypot(corner @ fx, corner @ fy)) if len(a) >= 6 else np.hypot(fx[2], fy[2])
        if 0.05 <= worst <= 3.0:                     # not spot on already, and believable
            fits[font] = (fx, fy)

    def move(q, fx, fy):
        q = np.asarray(q, float)
        return np.column_stack([q[:, 0] + q[:, 0] * fx[0] + q[:, 1] * fx[1] + fx[2],
                                q[:, 1] + q[:, 0] * fy[0] + q[:, 1] * fy[1] + fy[2]])
    for f in vec["fills"]:
        if f.get("text") in fits and f["color"] != "#ffffff":
            f["contours"] = [move(c, *fits[f["text"]]) for c in f["contours"]]
        elif f.get("text"):
            f["contours"] = [np.asarray(c, float) for c in f["contours"]]
    for i, font, _ in vec.get("text_paths") or []:
        if font in fits:
            vec["paths"][i] = move(vec["paths"][i], *fits[font])

    # then each letter on its own, a little way either side of that (a font's letters aren't all off
    # alike), to a tenth of a pixel
    G = 5                                             # ±0.5 mm
    shift = {}
    for f in vec["fills"]:
        if not f.get("text") or f["color"] == "#ffffff":
            continue
        allp = np.vstack(f["contours"]) * k
        x0, y0 = np.floor(allp.min(axis=0)).astype(int) - 2
        x1, y1 = np.ceil(allp.max(axis=0)).astype(int) + 3
        if x0 - G < 0 or y0 - G < 0 or x1 + G > W or y1 + G > H:
            continue
        t = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillPoly(t, [np.round((c * k - 0.5 - (x0, y0)) * 16).astype(np.int32).reshape(-1, 1, 2)
                         for c in f["contours"]], 1, cv2.LINE_8, 4)
        if t.sum() < 12:
            continue
        t = t.astype(np.float32)
        m = cv2.matchTemplate(ink_of(f["color"])[y0 - G:y1 + G, x0 - G:x1 + G], t, cv2.TM_CCORR)
        _, best, _, (bx, by) = cv2.minMaxLoc(m)
        if best / t.sum() < 0.6:
            continue                                  # not found: leave it be
        def sub(a, b, c):                             # the peak between pixels (a parabola through three)
            d = a - 2 * b + c
            return 0.0 if d >= 0 else 0.5 * (a - c) / d
        ox = sub(m[by, bx - 1], m[by, bx], m[by, bx + 1]) if 0 < bx < m.shape[1] - 1 else 0.0
        oy = sub(m[by - 1, bx], m[by, bx], m[by + 1, bx]) if 0 < by < m.shape[0] - 1 else 0.0
        d = np.array([bx - G + ox, by - G + oy]) / k
        if np.hypot(*d) > 0.02:
            f["contours"] = [c + d for c in f["contours"]]
            shift[f["el"]] = d
    for f in vec["fills"]:
        if f.get("text"):
            f["contours"] = [np.round(c, 3).tolist() for c in f["contours"]]
    for i, _, el in vec.get("text_paths") or []:
        if el in shift:
            vec["paths"][i] = vec["paths"][i] + shift[el]


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _mark_clips(svg_path):
    """pdftocairo clips with clip-path on groups, which svgelements ignores. Mark each clipped group
    data-clip="i j ..." (every clip it's inside: svgelements passes attributes down to the shapes in
    it) and work out each clip's outline in the same px as the shapes -> [contours (Nx2 px)]."""
    import xml.etree.ElementTree as ET
    import svgelements as se
    tree = ET.parse(str(svg_path))
    root = tree.getroot()
    defs = {}
    for el in root.iter():
        if _local(el.tag) == "clipPath" and el.get("id"):
            defs[el.get("id")] = el
    vb = [float(v) for v in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if v] or None
    top = se.Matrix()
    if vb and len(vb) == 4 and root.get("width") and root.get("height"):
        sx = se.Length(root.get("width")).value() / vb[2]
        sy = se.Length(root.get("height")).value() / vb[3]
        top = se.Matrix(f"translate({-vb[0]},{-vb[1]})") * se.Matrix(f"scale({sx},{sy})")
    clips = []

    def outline(cid, m):
        out = []
        for ch in defs[cid].iter():
            d = ch.get("d") if _local(ch.tag) == "path" else None
            if _local(ch.tag) == "rect":
                x, y = float(ch.get("x", 0)), float(ch.get("y", 0))
                w, h = float(ch.get("width", 0)), float(ch.get("height", 0))
                d = f"M {x} {y} L {x + w} {y} L {x + w} {y + h} L {x} {y + h} Z"
            if not d:
                continue
            p = se.Path(d) * ((se.Matrix(ch.get("transform")) if ch.get("transform") else se.Matrix()) * m)
            p.reify()
            for sub in p.as_subpaths():
                pts = _flatten(se.Path(sub), 1.0)
                if len(pts) >= 3:
                    out.append(np.asarray(pts, float))
        return out

    def walk(node, m, inside):
        tag = _local(node.tag)
        if tag in ("defs", "clipPath", "mask", "symbol", "pattern", "marker"):
            return
        if node.get("transform"):
            m = se.Matrix(node.get("transform")) * m
        if tag == "use":                                 # glyphs (passed down to the shapes it uses): by font
            href = node.get("{http://www.w3.org/1999/xlink}href") or node.get("href") or ""
            font = re.match(r"#glyph-(\d+)-", href)
            node.set("data-text", font.group(1) if font else "u")
        ref = re.match(r"url\(#([^)]+)\)", node.get("clip-path") or "")
        if ref and ref.group(1) in defs:
            shape = outline(ref.group(1), m)
            if shape:
                clips.append(shape)
                inside = inside + [len(clips) - 1]
                node.set("data-clip", " ".join(map(str, inside)))
        for ch in node:
            walk(ch, m, inside)

    walk(root, top, [])
    tree.write(str(svg_path))
    return clips


def _inside(pts, contours):
    """Which points (Nx2) are inside the shape the contours make (even-odd)."""
    x, y = pts[:, 0:1], pts[:, 1:2]
    odd = np.zeros(len(pts), bool)
    for c in contours:
        x1, y1 = c[:, 0], c[:, 1]
        x2, y2 = np.roll(x1, -1), np.roll(y1, -1)
        cross = (y1 > y) != (y2 > y)
        with np.errstate(divide="ignore", invalid="ignore"):
            xs = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        odd ^= (np.sum(cross & (x < xs), axis=1) % 2).astype(bool)
    return odd


def _clip_line(a, shapes, step=0.05):
    """A polyline (Nx2 mm) cut to what's inside every clip shape -> [polylines]."""
    ok = np.ones(len(a), bool)
    for c in shapes:
        ok &= _inside(a, c)
    if ok.all():
        return [a]
    # finely, so it's cut where it crosses the edge (to within `step`)
    seg = np.hypot(*np.diff(a, axis=0).T)
    pts = [a[:1]]
    for p, q, L in zip(a[:-1], a[1:], seg):
        n = max(1, int(math.ceil(L / step)))
        pts.append(p + (q - p) * (np.arange(1, n + 1)[:, None] / n))
    d = np.vstack(pts)
    ok = np.ones(len(d), bool)
    for c in shapes:
        ok &= _inside(d, c)
    out, run = [], []
    for i in np.flatnonzero(np.diff(np.concatenate([[0], ok.astype(np.int8), [0]]))).reshape(-1, 2):
        run = d[i[0]:i[1]]
        if len(run) >= 2:
            # back to the corners it had (the fine points between them were only for finding the edge)
            keep = np.ones(len(run), bool)
            if len(run) > 2:
                v1, v2 = run[1:-1] - run[:-2], run[2:] - run[1:-1]
                keep[1:-1] = np.abs(v1[:, 0] * v2[:, 1] - v1[:, 1] * v2[:, 0]) > 1e-9
            out.append(run[keep])
    return out


def svg_page(svg_path):
    """An SVG page (from pdftocairo) -> vector page in mm. Strokes and the outlines of filled shapes
    (so text plots as outlined letters) become polylines. Clipping is honoured: lines are cut to their
    clip, and a fill keeps its clip ("clip": [contours, ...], mm, each one even-odd) to be masked by."""
    import svgelements as se
    k = 25.4 / 96.0
    clips = [[c * k for c in shape] for shape in _mark_clips(svg_path)]
    boxes = [(np.vstack(s).min(axis=0), np.vstack(s).max(axis=0)) for s in clips]
    doc = se.SVG.parse(str(svg_path), reify=True)
    w_px, h_px = float(doc.width), float(doc.height)
    vb = doc.viewbox
    # pdftocairo sizes pages in pt; svgelements reports px at 96/in
    paths, colors, text_paths = [], [], []
    fills = []          # every filled shape, in paint order (white too: it covers what's under it)
    for ei, el in enumerate(doc.elements()):
        if not isinstance(el, se.Shape) or isinstance(el, se.Group):
            continue
        text = el.values.get("data-text")
        mine = [clips[int(i)] for i in str(el.values.get("data-clip") or "").split() if i.isdigit() and int(i) < len(clips)]
        f = getattr(el, "fill", None)
        if f is not None and f.value is not None and f.alpha != 0:
            try:
                contours = [np.array(_flatten(se.Path(sub), k)) for sub in se.Path(el).as_subpaths()]
                contours = [c for c in contours if len(c) >= 3]
                cut, gone = [], False
                if contours and mine:
                    allp = np.vstack(contours)
                    lo, hi = allp.min(axis=0), allp.max(axis=0)
                    for i in str(el.values.get("data-clip")).split():
                        shape, (blo, bhi) = clips[int(i)], boxes[int(i)]
                        if (hi < blo).any() or (lo > bhi).any():
                            gone = True                   # wholly outside its clip: never seen
                        elif not _inside(allp, shape).all():
                            cut.append([np.round(c, 3).tolist() for c in shape])
                if contours and not gone:
                    fills.append({"color": "#%02x%02x%02x" % (f.red, f.green, f.blue),
                                  "contours": [np.round(c, 3).tolist() for c in contours],
                                  **({"clip": cut} if cut else {}), **({"text": text, "el": ei} if text else {})})
            except Exception:  # noqa
                pass
        if _white(getattr(el, "stroke", None)) and _white(getattr(el, "fill", None)):
            continue                                  # invisible, or white on white paper
        try:
            path = se.Path(el)
        except Exception:  # noqa
            continue
        ink = el.stroke if not _white(getattr(el, "stroke", None)) else el.fill
        try:
            colour = "#%02x%02x%02x" % (ink.red, ink.green, ink.blue)
        except Exception:  # noqa
            colour = "#000000"
        for sub in path.as_subpaths():
            pts = _flatten(se.Path(sub), k)
            if len(pts) >= 2:
                for a in (_clip_line(np.array(pts), mine) if mine else [np.array(pts)]):
                    if np.sum(np.hypot(*np.diff(a, axis=0).T)) >= MIN_PATH_MM:
                        if text:
                            text_paths.append((len(paths), text, ei))
                        paths.append(a)
                        colors.append(colour)
    if vb is not None and (w_px <= 0 or h_px <= 0):
        w_px, h_px = vb.width, vb.height
    return {"kind": "vector", "v": VEC_VERSION, "paths": paths, "colors": colors, "fills": fills, "text_paths": text_paths,
            "w": round(w_px * k, 1), "h": round(h_px * k, 1)}


def _flatten(path, k):
    import svgelements as se
    pts = []
    for seg in path:
        if isinstance(seg, se.Move):
            pts.append((seg.end.x * k, seg.end.y * k))
        elif isinstance(seg, (se.Line, se.Close)):
            if seg.end is not None:
                pts.append((seg.end.x * k, seg.end.y * k))
        elif isinstance(seg, (se.CubicBezier, se.QuadraticBezier, se.Arc)):
            ctrl = [seg.start] + ([seg.control1, seg.control2] if isinstance(seg, se.CubicBezier) else
                                  [seg.control] if isinstance(seg, se.QuadraticBezier) else [seg.center]) + [seg.end]
            est = sum(math.hypot(b.x - a.x, b.y - a.y) for a, b in zip(ctrl, ctrl[1:])) * k
            n = max(2, min(200, int(est / CURVE_STEP_MM) + 1))
            for t in np.linspace(0, 1, n)[1:]:
                p = seg.point(t)
                pts.append((p.x * k, p.y * k))
    return pts


# ------------------------------------------------------------------ raster formats
def _unpack_lines(data, pos, width, height, bpp, white):
    """PWG/URF run-length image data -> (rows as bytes, new pos). Both formats share this scheme:
    a line-repeat byte, then packets: n < 128 repeats the next pixel n+1 times, n > 128 copies
    257-n literal pixels, 128 (URF only) fills the rest of the line with white."""
    bpx = max(1, bpp // 8)
    line_bytes = width * bpx if bpp >= 8 else (width * bpp + 7) // 8
    rows = []
    while len(rows) < height:
        rep = data[pos] + 1
        pos += 1
        line = bytearray()
        unit = bpx if bpp >= 8 else 1
        while len(line) < line_bytes:
            n = data[pos]
            pos += 1
            if n == 128:
                line += white * ((line_bytes - len(line)) // len(white) + 1)
                break
            if n < 128:
                line += data[pos:pos + unit] * (n + 1)
                pos += unit
            else:
                cnt = (257 - n) * unit
                line += data[pos:pos + cnt]
                pos += cnt
        rows += [bytes(line[:line_bytes])] * rep
    return rows[:height], pos


def _to_gray(rows, width, bpp, black_is_one):
    raw = np.frombuffer(b"".join(rows), np.uint8)
    if bpp == 1:
        bits = np.unpackbits(raw.reshape(len(rows), -1), axis=1)[:, :width]
        return np.where(bits == 1, 0, 255).astype(np.uint8) if black_is_one else (bits * 255).astype(np.uint8)
    img = raw.reshape(len(rows), width, bpp // 8)
    if img.shape[2] >= 3:
        g = (0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2]).astype(np.uint8)
    else:
        g = img[:, :, 0].copy()
    return 255 - g if black_is_one else g


def read_pwg(data):
    """PWG raster (PWG 5102.4) -> [(gray, w_mm, h_mm), ...]."""
    if data[:4] != b"RaS2":
        raise ValueError("not a PWG raster")
    pos, pages = 4, []
    while pos + 1796 <= len(data) and len(pages) < MAX_PAGES:
        hdr = data[pos:pos + 1796]
        pos += 1796
        u = lambda off: struct.unpack(">I", hdr[off:off + 4])[0]
        xdpi, ydpi = u(276), u(280)
        width, height, bpp, cspace = u(372), u(376), u(388), u(400)
        white = b"\x00" if cspace == 3 else b"\xff" * max(1, bpp // 8)   # 3 = black ink (K)
        rows, pos = _unpack_lines(data, pos, width, height, bpp, white)
        gray = _to_gray(rows, width, bpp, black_is_one=(cspace == 3))   # sgray: 0 is black, even at 1 bit
        pages.append((gray, width / xdpi * 25.4 if xdpi else None, height / ydpi * 25.4 if ydpi else None))
    return pages


def read_urf(data):
    """Apple raster (URF, "UNIRAST") -> [(gray, w_mm, h_mm), ...]."""
    if data[:8] != b"UNIRAST\x00":
        raise ValueError("not an Apple raster")
    count = struct.unpack(">I", data[8:12])[0]
    pos, pages = 12, []
    for _ in range(min(count or MAX_PAGES, MAX_PAGES)):
        if pos + 32 > len(data):
            break
        bpp, cspace = data[pos], data[pos + 1]
        width, height, dpi = struct.unpack(">III", data[pos + 12:pos + 24])
        pos += 32
        rows, pos = _unpack_lines(data, pos, width, height, bpp, b"\xff" * max(1, bpp // 8))
        gray = _to_gray(rows, width, bpp, black_is_one=False)
        pages.append((gray, width / dpi * 25.4 if dpi else None, height / dpi * 25.4 if dpi else None))
    return pages


# ------------------------------------------------------------------ style for bitmaps
def auto_style(gray):
    """Line art and text (mostly black and white) -> contour; photos (lots of mid-tones) -> hatch."""
    small = gray[::4, ::4]
    ink = small[small < 230]
    if ink.size < 50:
        return "contour"
    mid = np.count_nonzero((ink > 60) & (ink < 200)) / ink.size
    return "contour" if mid < 0.35 else "hatch"
