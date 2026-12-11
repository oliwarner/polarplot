#!/usr/bin/env python3
"""
img2gcode.py - turn an image into pen-plotter G-code.

Modes
  halftone : dots whose size follows tone (each dot is one spiral)
  fuzz     : horizontal scribble lines that zigzag more where it is darker
  radial   : like fuzz, but along arcs about a motor (that leg fixed per layer)
  contour : iso-lines of the image at several brightness levels (a "topographic" look)
  hatch   : tone-dependent hatching, 1 to 4 layers at different angles (engraving look)
  both    : contours + hatching
  centreline : handwriting / line art: one line down the middle of each dark stroke
  oneline    : the whole picture as one unbroken line that never lifts ("TSP art")
  oneline_lifts : the same, but the pen lifts rather than draw a long line across blank paper

Coordinates in the output are millimetres, origin at the TOP-LEFT of the drawing
area, X to the right, Y DOWN (same as the image). The firmware adds the offset
of the drawing area relative to the motors.

Pen: M3 = pen down, M5 = pen up.

Usage
  python3 img2gcode.py photo.jpg --width 400 --height 500 --mode hatch -o out.gcode
Needs: pip install opencv-python numpy
"""
import argparse
import math
import sys

import cv2
import numpy as np


# Bump when the lines made from the same picture and settings change (the hub caches them by those).
PATHS_VERSION = 2


# --------------------------------------------------------------------------- #
# Image preparation
# --------------------------------------------------------------------------- #
def load_gray(path, max_px):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        sys.exit(f"Could not read image: {path}")
    return limit_size(img, max_px)


def limit_size(img, max_px):
    h, w = img.shape[:2]
    s = max_px / max(h, w)
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    return img


def prepare_gray(img, contrast=True, invert=False):
    if contrast:
        img = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(img)
    if invert:
        img = 255 - img
    return img


# --------------------------------------------------------------------------- #
# Path generators (all return lists of Nx2 float arrays in IMAGE PIXELS)
# --------------------------------------------------------------------------- #
def contour_paths(gray, levels, blur, simplify):
    g = cv2.GaussianBlur(gray, (0, 0), blur) if blur > 0 else gray
    paths = []
    for i in range(1, levels + 1):
        thresh = int(255 * i / (levels + 1))
        _, bw = cv2.threshold(g, thresh, 255, cv2.THRESH_BINARY_INV)  # dark = white
        cnts, _ = cv2.findContours(bw, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        for c in cnts:
            if len(c) < 8:
                continue
            c = cv2.approxPolyDP(c, simplify, True)
            p = c[:, 0, :].astype(float)
            p = np.vstack([p, p[:1]])  # close loop
            paths.append(p)
    return paths


def hatch_paths(gray, spacing_px, layers, blur, min_run, angle=0.0, interleave=False, join=True):
    """Scanline hatching. Darker areas get more layers (more angles). `angle` turns them all
    (colour layers use different angles so their hatching doesn't coincide). interleave: every other
    row first, then the rows between (wet ink gets time to dry before its neighbour is drawn).
    join: a row carries on into the next one (back and forth) wherever the turn between them is short
    and stays on the dark area, so the pen only lifts where the area breaks up or turns back on itself.
    Off for pens that must draw every row the same way."""
    angle_off = angle
    g = cv2.GaussianBlur(gray, (0, 0), blur) if blur > 0 else gray
    dark = 1.0 - g.astype(np.float32) / 255.0
    h, w = dark.shape
    # (angle, darkness threshold): a pixel is hatched on a layer if darker than threshold
    schedule = [(45, 0.20), (135, 0.40), (0, 0.60), (90, 0.78)][:layers]
    paths = []
    diag = int(math.hypot(h, w)) + 4
    cx, cy = w / 2.0, h / 2.0
    step = max(1, int(round(spacing_px)))
    for a0, thr in schedule:
        angle = a0 + angle_off
        # Rotate the image so hatch lines become horizontal rows.
        M = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
        M[0, 2] += diag / 2 - cx
        M[1, 2] += diag / 2 - cy
        rot = cv2.warpAffine(dark, M, (diag, diag), flags=cv2.INTER_LINEAR, borderValue=0)
        Minv = cv2.invertAffineTransform(M)
        mask = rot > thr
        # the turns may run along the area's edge: a pixel's grace either side of it
        near = cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        rows = list(range(0, diag, step))
        passes = [rows[0::2], rows[1::2]] if interleave else [rows]
        for rows in passes:
            done, active = [], []                    # chain: [points (rotated px), run (x0, x1), y, ended right]
            for y in rows:
                row = mask[y]
                runs = []
                if row.any():
                    d = np.diff(np.concatenate([[0], row.view(np.int8), [0]]))
                    runs = [(float(a), float(b)) for a, b in zip(np.where(d == 1)[0], np.where(d == -1)[0] - 1)
                            if b - a >= min_run]
                took_c, took_r = set(), {}
                if join and active and runs:
                    cand = []
                    for ci, (pts, run, cy0, right) in enumerate(active):
                        ex = run[1] if right else run[0]
                        for ri, (a, b) in enumerate(runs):
                            bx = b if right else a
                            dist = math.hypot(bx - ex, y - cy0)
                            if dist <= 4.0 * step and _inside(near, (ex, cy0), (bx, y)):
                                cand.append((dist, ci, ri))
                    for dist, ci, ri in sorted(cand):
                        if ci not in took_c and ri not in took_r:
                            took_c.add(ci)
                            took_r[ri] = ci
                nxt = []
                for ci, c in enumerate(active):
                    if ci not in took_c:
                        done.append(c[0])
                for ri, (a, b) in enumerate(runs):
                    if ri in took_r:
                        pts, _, _, right = active[took_r[ri]]
                        # carry on: in at the end nearest the last row's end, out at the other
                        pts += [(b, y), (a, y)] if right else [(a, y), (b, y)]
                        nxt.append([pts, (a, b), y, not right])
                    else:
                        nxt.append([[(a, y), (b, y)], (a, b), y, True])
                active = nxt
            done += [c[0] for c in active]
            for pts in done:
                pts = np.array(pts, dtype=np.float32)
                back = (Minv[:, :2] @ pts.T).T + Minv[:, 2]
                paths.append(back.astype(float))
    return paths


def _dark_map(gray, blur):
    g = cv2.GaussianBlur(gray, (0, 0), blur) if blur > 0 else gray
    return 1.0 - g.astype(np.float32) / 255.0


def halftone_paths(gray, spacing_px, pen_px, blur, angle_deg=45.0, rmax_frac=0.55):
    """Dots on a rotated grid; dot AREA follows darkness. Each dot is one outward spiral,
    so it is a single pen-down stroke. Returned in serpentine row order (no reordering needed)."""
    h, w = gray.shape
    if (w / spacing_px) * (h / spacing_px) > 60000:
        raise ValueError("Too many dots - increase the spacing.")
    dark = _dark_map(gray, blur)
    k = max(1, int(spacing_px))
    avg = cv2.blur(dark, (k, k))                 # tone averaged over about one cell
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    cx, cy = w / 2.0, h / 2.0
    n = int(math.hypot(w, h) / spacing_px / 2) + 2
    rmax = spacing_px * rmax_frac
    pitch = max(pen_px * 0.9, 0.5)
    paths = []
    for j in range(-n, n + 1):
        row = []
        for i in range(-n, n + 1):
            x = cx + (i * ca - j * sa) * spacing_px
            y = cy + (i * sa + j * ca) * spacing_px
            if x < 0 or y < 0 or x >= w or y >= h:
                continue
            R = rmax * math.sqrt(float(avg[int(y), int(x)]))
            if R < 0.3 * pen_px:
                continue                          # too light: leave paper white
            if R < 0.6 * pen_px:                  # smaller than the pen: just a tap
                d = max(pen_px * 0.1, 0.2)
                row.append(np.array([[x - d, y], [x + d, y]]))
                continue
            turns = R / pitch
            th = np.linspace(0, 2 * math.pi * turns, max(8, int(turns * 16)) + 1)
            r = pitch * th / (2 * math.pi)
            row.append(np.column_stack([x + r * np.cos(th), y + r * np.sin(th)]))
        paths += row[::-1] if j % 2 else row
    return paths


def _tri(ph):
    """Triangle wave in [-1, 1]; 0 at phase 0.25, -1 at 0.5, +1 at 1.0."""
    return 4.0 * np.abs((ph % 1.0) - 0.5) - 1.0


def fuzz_paths(gray, spacing_px, amp_px, pen_px, blur, center=None, chord_px=None, thr=0.10, one_way=False):
    """Scribble shading. Rows run across the image; where the image is dark the pen zigzags
    across the row, faster the darker it is (more ink); where it is light it runs nearly
    straight, and where it is white the pen lifts. Neighbouring rows are joined end to end
    in a serpentine so the pen stays down as much as possible.

    center=None   : straight horizontal rows (linear fuzz)
    center=(x, y) : rows are circular arcs about that point (radial fuzz). With the point at a
                    motor, every arc is a constant length of that motor's string: that leg stays
                    fixed for the layer and only the other leg moves. The zigzag is across the
                    arc; after a layer the fixed leg is let out one step to the next arc.
    """
    h, w = gray.shape
    dark = _dark_map(gray, blur)
    hp_min = max(1.5 * pen_px, 2.0)              # shortest half-wiggle, px
    fmax = 1.0 / (2.0 * hp_min)                  # wiggle cycles per px at full black
    gap = max(3 * pen_px, 2.0 * hp_min)          # bridge gaps shorter than this
    min_run = 2.0 * hp_min

    rows = []                                    # (length along row, mapper(u, v) -> x, y)
    if center is None:
        for y0 in np.arange(spacing_px / 2, h, spacing_px):
            rows.append((float(w), lambda u, v, y0=y0: (u, y0 + v + 0.0 * u)))
    else:
        cx, cy = center
        corners = np.array([[0, 0], [w, 0], [w, h], [0, h]], float)
        rmax = float(np.hypot(corners[:, 0] - cx, corners[:, 1] - cy).max())
        inside = 0 <= cx <= w and 0 <= cy <= h
        if inside:
            rmin, p0, p1 = 0.0, 0.0, 2 * math.pi
        else:
            rmin = math.hypot(min(max(cx, 0), w) - cx, min(max(cy, 0), h) - cy)
            mid = math.atan2(h / 2 - cy, w / 2 - cx)
            ang = np.arctan2(corners[:, 1] - cy, corners[:, 0] - cx)
            rel = (ang - mid + math.pi) % (2 * math.pi) - math.pi
            p0, p1 = mid + rel.min(), mid + rel.max()
        for r in np.arange(rmin + spacing_px / 2, rmax + spacing_px, spacing_px):
            rows.append(((p1 - p0) * r,
                         lambda u, v, r=r: (cx + (r + v) * np.cos(p0 + u / r),
                                            cy + (r + v) * np.sin(p0 + u / r))))

    row_runs = []
    ladder = [thr, 0.55, 0.30, 0.78]             # used when amp == 0 (see below)
    for ridx, (ulen, mp) in enumerate(rows):
        u = np.arange(0.0, ulen, 1.0)
        if len(u) < 2:
            row_runs.append([])
            continue
        x, y = mp(u, 0.0)
        xi, yi = np.rint(x).astype(int), np.rint(y).astype(int)
        ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
        d = np.zeros(len(u), np.float32)
        d[ok] = dark[yi[ok], xi[ok]]
        # With zero amplitude the pen only moves along the arc, so tone can't come from wiggle;
        # instead alternate layers get different darkness cutoffs (4 tone levels).
        on = d > (thr if amp_px > 0 else ladder[ridx % 4])
        runs = []
        if on.any():
            edges = np.diff(np.concatenate([[0], on.view(np.int8), [0]]))
            for s0, e0 in zip(np.where(edges == 1)[0], np.where(edges == -1)[0] - 1):
                if runs and s0 - runs[-1][1] <= gap:
                    runs[-1][1] = e0
                else:
                    runs.append([s0, e0])
        out = []
        for s0, e0 in runs:
            if e0 - s0 < min_run:
                continue
            us, dd = u[s0:e0 + 1], d[s0:e0 + 1]
            cph = np.concatenate([[0.0], np.cumsum(fmax * 0.5 * (dd[1:] + dd[:-1]))])
            m = int((cph[-1] - 0.25) / 0.5) + 1 if cph[-1] >= 0.25 else 0
            ue = np.interp(0.25 + 0.5 * np.arange(m), cph, us) if m > 0 else np.empty(0)
            grid = np.arange(us[0], us[-1], chord_px) if chord_px else np.empty(0)
            uc = np.unique(np.concatenate([[us[0], us[-1]], ue, grid]))
            k_amp = 0.35 + 0.65 * np.interp(uc, us, dd)   # lighter areas wiggle less
            vv = amp_px * k_amp * _tri(0.25 + np.interp(uc, us, cph))
            vv[0] = vv[-1] = 0.0
            px_, py_ = mp(uc, vv)
            out.append(np.column_stack([px_, py_]))
        row_runs.append(out)

    # Serpentine: alternate direction each row and chain runs whose ends are close.
    # Paths come out in row order and must stay that way: finish a row/arc completely (lifting
    # the pen between its separate runs) before moving to the next one. The pen only stays down
    # across a row change, from the end of one row to the start of the next.
    link = spacing_px * 2.5
    paths, cur = [], None
    for k, runs in enumerate(row_runs):
        seq = [r[::-1] for r in runs[::-1]] if k % 2 and not one_way else runs
        for n, r in enumerate(seq):
            # one way: every row is drawn the same way, so a row never carries on into the next
            if n == 0 and cur is not None and not one_way and math.hypot(*(cur[-1] - r[0])) <= link:
                cur = np.vstack([cur, r])
            else:
                if cur is not None:
                    paths.append(cur)
                cur = r
    if cur is not None:
        paths.append(cur)
    return paths


# --------------------------------------------------------------------------- #
# Centreline ("handwriting"): one line down the middle of every dark stroke
# --------------------------------------------------------------------------- #
# Neighbour bits, clockwise from north: P2=N(1) P3=NE(2) P4=E(4) P5=SE(8) P6=S(16) P7=SW(32) P8=W(64) P9=NW(128)
_NB = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]


_CODE_K = np.zeros((3, 3), np.float32)
for _bit, (_dy, _dx) in enumerate(_NB):
    _CODE_K[1 + _dy, 1 + _dx] = 1 << _bit


def _codes(img):
    """8-neighbour bit code of every pixel of a 0/1 uint8 image."""
    return cv2.filter2D(img, cv2.CV_16S, _CODE_K, borderType=cv2.BORDER_CONSTANT).astype(np.uint8)


def _zs_luts():
    luts = []
    for step in (0, 1):
        lut = np.zeros(256, np.uint8)
        for c in range(256):
            P = [(c >> i) & 1 for i in range(8)]          # P2..P9
            B = sum(P)
            A = sum(P[i] == 0 and P[(i + 1) % 8] == 1 for i in range(8))
            p2, p3, p4, p5, p6, p7, p8, p9 = P
            cond = (p2 * p4 * p6 == 0 and p4 * p6 * p8 == 0) if step == 0 else (p2 * p4 * p8 == 0 and p2 * p6 * p8 == 0)
            lut[c] = 2 <= B <= 6 and A == 1 and cond
        luts.append(lut)
    return luts


_ZS = _zs_luts()


def _redundant_lut():
    """A pixel the line doesn't need: not an end (2+ neighbours) and a "simple point": its
    neighbours make one 8-connected group (so they stay joined without it) and the background
    around it is one 4-connected group (so taking it out opens no gap or hole)."""
    ring = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]   # same order as _NB

    def groups(cells, adj):
        cells, n = set(cells), 0
        while cells:
            n += 1
            todo = [cells.pop()]
            while todo:
                a = todo.pop()
                for b in [c for c in cells if adj(a, c)]:
                    cells.discard(b)
                    todo.append(b)
        return n

    lut = np.zeros(256, np.uint8)
    for c in range(256):
        fg = [ring[i] for i in range(8) if (c >> i) & 1]
        bg = [ring[i] for i in range(8) if not (c >> i) & 1]
        if len(fg) < 2:
            continue
        adj8 = lambda a, b: max(abs(a[0] - b[0]), abs(a[1] - b[1])) == 1
        adj4 = lambda a, b: abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
        # background groups that touch the pixel side-on (a corner-only gap isn't a gap in 8-connectivity)
        bg_touching = 0
        left = set(bg)
        while left:
            grp, todo = set(), [left.pop()]
            while todo:
                a = todo.pop()
                grp.add(a)
                for b in [q for q in left if adj4(a, q)]:
                    left.discard(b)
                    todo.append(b)
            bg_touching += any(abs(a[0]) + abs(a[1]) == 1 for a in grp)
        lut[c] = groups(fg, adj8) == 1 and bg_touching == 1
    return lut


_REDUNDANT = _redundant_lut()
_POP = np.array([bin(c).count("1") for c in range(256)], np.uint8)


def thin(bw):
    """Zhang-Suen thinning of a 0/1 uint8 image, then stair-steps removed, so a line is one pixel
    wide and 8-connected (a pixel on a plain line has exactly two neighbours)."""
    img = bw.astype(np.uint8).copy()
    ys, xs = np.nonzero(img)
    if not len(ys):
        return img
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    sub = img[y0:y1, x0:x1].copy()
    while True:
        changed = False
        for lut in _ZS:
            kill = (sub == 1) & (lut[_codes(sub)] == 1)
            if kill.any():
                sub[kill] = 0
                changed = True
        if not changed:
            break
    # Zhang-Suen leaves stair-steps: pixels with three neighbours that make a line look like a
    # crossing. Take out every pixel the line doesn't need, a quarter of the grid at a time (pixels
    # in one quarter are never neighbours, so taking several out at once can't break a line).
    hh, ww = sub.shape
    yy, xx = np.mgrid[0:hh, 0:ww]
    for _ in range(4):
        changed = False
        for qy in (0, 1):
            for qx in (0, 1):
                kill = (sub == 1) & (yy % 2 == qy) & (xx % 2 == qx) & (_REDUNDANT[_codes(sub)] == 1)
                if kill.any():
                    sub[kill] = 0
                    changed = True
        if not changed:
            break
    img[:] = 0
    img[y0:y1, x0:x1] = sub
    return img


def _smooth(pts, sigma, closed):
    if sigma <= 0 or len(pts) < 5:
        return pts
    r = int(3 * sigma)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    if closed:
        ext = np.concatenate([pts[-r - 1:-1], pts, pts[1:r + 1]]) if len(pts) > r + 1 else pts
        out = np.column_stack([np.convolve(ext[:, i], k, "same") for i in (0, 1)])
        out = out[r:r + len(pts)] if len(pts) > r + 1 else out
        out[-1] = out[0]
        return out
    ext = np.concatenate([np.repeat(pts[:1], r, 0), pts, np.repeat(pts[-1:], r, 0)])
    out = np.column_stack([np.convolve(ext[:, i], k, "same") for i in (0, 1)])[r:r + len(pts)]
    out[0], out[-1] = pts[0], pts[-1]                # the ends stay where the stroke ends
    return out


def centreline_paths(gray, blur, simplify, min_len_px, threshold=None, measured=None):
    # min_len_px: lone marks shorter than this are dropped (pieces of letters never are)
    """Handwriting, line art, signatures: dark strokes become a single pen line down their middle,
    whatever their width (the operator picks a pen as wide as the strokes). The strokes are
    thresholded (Otsu unless `threshold` = darkness 0..1), thinned to a skeleton, short spurs that
    thinning leaves at corners are pruned, and at each crossing the branches that carry straight on
    are joined, so a stroke runs through an x or a t the way it was written. Dots become taps.
    measured: a dict that gets "stroke_px", the typical width of the strokes."""
    g = cv2.GaussianBlur(gray, (0, 0), blur) if blur > 0 else gray
    if threshold is None:
        t, _ = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        t = min(t, 235.0)
    else:
        t = 255.0 * (1.0 - float(threshold))
    bw = (g < t).astype(np.uint8)
    n, lab, st, cen = cv2.connectedComponentsWithStats(bw, connectivity=8)
    if n <= 1:
        return []
    dist = cv2.distanceTransform(bw, cv2.DIST_L2, 3)
    # stroke width: twice the distance to the edge along the ridge of each stroke (local maxima of
    # the distance; a big blob adds only its own ridge, so it doesn't skew this like a plain median)
    ridge = (dist > 0) & (dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8)))
    stroke_w = max(1.0, 2.0 * float(np.median(dist[ridge]))) if ridge.any() else 2.0
    # lose specks; fill pinholes inside strokes (they would turn into little loops)
    speck = max(3.0, 0.25 * stroke_w * stroke_w)
    keep = np.zeros(n, bool)
    keep[1:] = st[1:, cv2.CC_STAT_AREA] >= speck
    bw = keep[lab].astype(np.uint8)
    nh, hlab, hst, _ = cv2.connectedComponentsWithStats(1 - bw, connectivity=4)
    small = np.zeros(nh, bool)
    # pinholes only: the eye of a small e or a can be barely bigger than the stroke is wide
    small[1:] = (hst[1:, cv2.CC_STAT_AREA] < max(3.0, 0.1 * stroke_w * stroke_w)) & (hst[1:, 0] > 0) & (hst[1:, 1] > 0) & \
        (hst[1:, 0] + hst[1:, 2] < bw.shape[1]) & (hst[1:, 1] + hst[1:, 3] < bw.shape[0])
    bw[small[hlab]] = 1
    dist = cv2.distanceTransform(bw, cv2.DIST_L2, 3)

    sk = thin(bw)
    if sk.any():                                   # better: the distance on the centreline is W/2
        stroke_w = max(1.0, 2.0 * float(np.median(dist[sk == 1])))
    half = stroke_w / 2
    if measured is not None:
        measured["stroke_px"] = stroke_w
    h, w = sk.shape
    cnt = _POP[_codes(sk)] * sk
    junction = (sk == 1) & (cnt >= 3)
    # grow each crossing by a pixel: right beside it, pixels of different branches can touch
    # corner to corner, and a walk along one branch would slip into the other
    junction = (cv2.dilate(junction.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & (sk == 1)
    nj, jlab = cv2.connectedComponents(junction.astype(np.uint8), connectivity=8)
    jys, jxs = np.nonzero(junction)
    jcen = np.zeros((nj, 2))
    if len(jys):
        np.add.at(jcen, jlab[jys, jxs], np.column_stack([jxs, jys]).astype(float))
        jcount = np.bincount(jlab[jys, jxs], minlength=nj).astype(float)
        jcen[1:] /= np.maximum(jcount[1:, None], 1)

    chain = (sk == 1) & ~junction
    seen = np.zeros_like(chain)

    def nbrs(y, x, mask):
        out = []
        for dy, dx in ((-1, 0), (0, 1), (1, 0), (0, -1), (-1, 1), (1, 1), (1, -1), (-1, -1)):   # 4-nbrs first
            yy, xx = y + dy, x + dx
            if 0 <= yy < h and 0 <= xx < w and mask[yy, xx]:
                out.append((yy, xx))
        return out

    def junctions_at(y, x):
        out = []
        for dy, dx in _NB:
            yy, xx = y + dy, x + dx
            if 0 <= yy < h and 0 <= xx < w and junction[yy, xx] and int(jlab[yy, xx]) not in out:
                out.append(int(jlab[yy, xx]))
        return out

    def walk(y, x):
        pts = [(y, x)]
        seen[y, x] = True
        while True:
            nxt = [q for q in nbrs(y, x, chain) if not seen[q]]
            if not nxt:
                return pts
            y, x = nxt[0]
            seen[y, x] = True
            pts.append((y, x))

    # edges: [points (x, y) float array, node at start, node at end]; node 0 = a free end
    edges, dots = [], []
    cys, cxs = np.nonzero(chain)
    ccount = _POP[_codes(chain.astype(np.uint8))]
    order = np.argsort(ccount[cys, cxs] != 1, kind="stable")     # walk from chain ends first
    for i in order:
        y, x = int(cys[i]), int(cxs[i])
        if seen[y, x]:
            continue
        pts = walk(y, x)
        if len(pts) > 2 and ccount[y, x] != 1 and max(abs(pts[-1][0] - y), abs(pts[-1][1] - x)) <= 1:
            pts.append(pts[0])                                     # a closed loop (an o, a zero)
            edges.append([np.array([(px, py) for py, px in pts], float), -1, -1])
            continue
        ja, jb = junctions_at(*pts[0]), junctions_at(*pts[-1])
        a = ja[0] if ja else 0
        # the far end: a different crossing if it touches one (a chain of a pixel or two between two
        # crossings touches both with the same pixels)
        b = next((j for j in jb if j != a), jb[0] if jb else 0)
        arr = [(px, py) for py, px in pts]
        if a:
            arr.insert(0, tuple(jcen[a]))
        if b:
            arr.append(tuple(jcen[b]))
        if a and a == b and len(pts) <= 2:
            continue                                               # a sliver inside one crossing
        edges.append([np.array(arr, float), a, b])
    # junction clusters touching each other with no chain between them: nothing to do, their
    # centroids are a pixel or two apart and paths that end there overlap anyway.
    # isolated junction clusters (a blob that thinned to a knot) and single-pixel dots
    for j in range(1, nj):
        if not any(e[1] == j or e[2] == j for e in edges):
            dots.append(jcen[j])
    nb, blab, _, bcen = cv2.connectedComponentsWithStats(bw, connectivity=8)
    has = np.zeros(nb, bool)
    has[blab[sk == 1]] = True
    for b in range(1, nb):
        if not has[b]:
            dots.append(bcen[b].astype(float))
    lone = (sk == 1) & (cnt == 0)
    for y, x in zip(*np.nonzero(lone)):
        dots.append(np.array([x, y], float))

    # a fat crossing (an x drawn with a broad pen) thins to two junctions joined by a short bridge:
    # treat them as one crossing, so the strokes can be paired straight through it
    root = list(range(nj + 1))

    def find(a):
        while root[a] != a:
            root[a] = root[root[a]]
            a = root[a]
        return a

    reach = max(3.0, 1.5 * stroke_w)

    def away(p, from_pt):
        """Unit vector from from_pt to the point `reach` along polyline p (p starts near from_pt)."""
        d = np.cumsum(np.r_[0, np.hypot(*np.diff(p, axis=0).T)])
        k = min(int(np.searchsorted(d, reach)), len(p) - 1)
        v = p[k] - from_pt
        n_ = math.hypot(*v)
        return v / n_ if n_ > 1e-6 else np.zeros(2)

    def crosses_straight(i, e):
        """Is bridge e (edge i) the middle of an x: four other branches that pair into two straight lines?"""
        a, b = e[1], e[2]
        mid = (jcen[a] + jcen[b]) / 2
        vs = []
        for k, f in enumerate(edges):
            if k == i:
                continue
            for side, nd in ((0, f[1]), (1, f[2])):
                if nd in (a, b):
                    vs.append(away(f[0] if side == 0 else f[0][::-1], mid))
        if len(vs) != 4:
            return False
        best = max(max(float(vs[0] @ vs[j]), float(vs[x] @ vs[y]))
                   for j, (x, y) in ((1, (2, 3)), (2, (1, 3)), (3, (1, 2))))
        return best < -0.6

    bridged = []
    for i, e in enumerate(edges):
        short = e[1] > 0 and e[2] > 0 and e[1] != e[2] and path_length(e[0])
        if short and (short < 1.2 * stroke_w or (short < 2.2 * stroke_w and crosses_straight(i, e))):
            root[find(e[1])] = find(e[2])
        else:
            bridged.append(e)
    if len(bridged) != len(edges):
        groups = {}
        for j in range(1, nj):
            groups.setdefault(find(j), []).append(j)
        for r_, js in groups.items():
            if len(js) > 1:
                jcen[r_] = np.mean([jcen[j] for j in js], axis=0)
        edges = []
        for p, a, b in bridged:
            a2, b2 = (find(a) if a > 0 else a), (find(b) if b > 0 else b)
            p = p.copy()
            if a2 != a:
                p[0] = jcen[a2]
            if b2 != b:
                p[-1] = jcen[b2]
            edges.append([p, a2, b2])

    # prune spurs: a branch from a crossing to a free end that is shorter than the stroke is thick
    # there is a thinning artefact, not something that was written. Repeat: pruning can expose more.
    for _ in range(3):
        deg = np.zeros(nj + 1, int)
        for e in edges:
            for nd in (e[1], e[2]):
                if nd > 0:
                    deg[nd] += 1
        kept = []
        for e in edges:
            free = (e[1] == 0) != (e[2] == 0)
            if free:
                nd = e[1] or e[2]
                c = jcen[nd]
                r = float(dist[int(round(c[1])), int(round(c[0]))]) if 0 <= c[1] < h and 0 <= c[0] < w else half
                if deg[nd] >= 3 and path_length(e[0]) < 0.8 * r + 1.0:
                    deg[nd] -= 1
                    continue
            kept.append(e)
        if len(kept) == len(edges):
            break
        edges = kept

    # at each crossing, join the branches that carry on most nearly straight

    def leaving(e, side):
        p = e[0] if side == 0 else e[0][::-1]
        d = np.cumsum(np.r_[0, np.hypot(*np.diff(p, axis=0).T)])
        k = min(int(np.searchsorted(d, reach)), len(p) - 1)
        v = p[k] - p[0]
        n_ = math.hypot(*v)
        return v / n_ if n_ > 1e-6 else np.zeros(2)

    ends = {}                                                      # node -> [(edge, side)]
    for i, e in enumerate(edges):
        for side, nd in ((0, e[1]), (1, e[2])):
            if nd > 0:
                ends.setdefault(nd, []).append((i, side))
    link = {}
    for nd, es in ends.items():
        if len(es) == 2 and es[0][0] != es[1][0]:
            link[es[0]], link[es[1]] = es[1], es[0]
            continue
        cand = []
        for a in range(len(es)):
            for b in range(a + 1, len(es)):
                if es[a][0] == es[b][0]:
                    continue
                c = float(leaving(edges[es[a][0]], es[a][1]) @ leaving(edges[es[b][0]], es[b][1]))
                if c < -0.55:
                    cand.append((c, es[a], es[b]))
        for c, ea, eb in sorted(cand):
            if ea not in link and eb not in link:
                link[ea], link[eb] = eb, ea

    used = [False] * len(edges)
    strokes = []

    def chain_from(i, side):
        """Follow linked edges, entering edge i at `side`."""
        out = []
        while i is not None and not used[i]:
            used[i] = True
            p = edges[i][0] if side == 0 else edges[i][0][::-1]
            out.append(p if not out else p[1:])
            nxt = link.get((i, 1 - side))
            i, side = nxt if nxt else (None, 0)
        return np.vstack(out)

    for i, e in enumerate(edges):                                  # start at an unlinked end
        if used[i]:
            continue
        if e[1] == -1:
            used[i] = True
            strokes.append((e[0], True, False))
            continue
        for side in (0, 1):
            if (i, side) not in link:
                lone_mark = e[1] == 0 and e[2] == 0
                strokes.append((chain_from(i, side), False, lone_mark))
                break
    for i in range(len(edges)):                                    # what's left is in rings
        if not used[i]:
            p = chain_from(i, 0)
            strokes.append((np.vstack([p, p[:1]]), True, False))

    paths = []
    sig = max(0.8, 0.35 * stroke_w)
    for p, closed, lone_mark in strokes:
        p = _smooth(p, sig, closed or (len(p) > 3 and math.dist(p[0], p[-1]) < 1.0))
        if simplify > 0 and len(p) > 2:
            p = cv2.approxPolyDP(p.astype(np.float32).reshape(-1, 1, 2), simplify, False)[:, 0, :].astype(float)
        # every piece of a letter is kept, however short (an e's bar, a t's cross); min_len only
        # drops marks on their own that are smaller than that: dust, specks, scanner noise
        length = path_length(p)
        if not lone_mark or length >= min_len_px:
            paths.append(p)
        elif length < 1.5 * stroke_w:
            dots.append(p.mean(axis=0))            # a dot that thinned to a dash: a dot (specks went earlier)
    tap = max(0.5, 0.15 * stroke_w)
    for c in dots:                                 # dots that are meant (an i's, a full stop) are blobs, not specks
        paths.append(np.array([[c[0] - tap, c[1]], [c[0] + tap, c[1]]]))
    return paths


# --------------------------------------------------------------------------- #
# Path post-processing
# --------------------------------------------------------------------------- #
def path_length(p):
    return float(np.sum(np.hypot(*np.diff(p, axis=0).T))) if len(p) > 1 else 0.0


def order_paths(paths, reverse=True):
    """Greedy nearest-neighbour ordering, allowing a path to be reversed (unless reverse=False: pens
    that must always be drawn the way the path goes)."""
    if not paths:
        return []
    n = len(paths)
    starts = np.array([p[0] for p in paths])
    ends = np.array([p[-1] for p in paths])
    used = np.zeros(n, bool)
    cur = np.array([0.0, 0.0])
    out = []
    for _ in range(n):
        ds = np.hypot(*(starts - cur).T)
        de = np.hypot(*(ends - cur).T)
        ds[used] = np.inf
        de[used] = np.inf
        if not reverse:
            de[:] = np.inf
        i, j = int(np.argmin(ds)), int(np.argmin(de))
        if ds[i] <= de[j]:
            used[i] = True
            out.append(paths[i])
            cur = ends[i]
        else:
            used[j] = True
            out.append(paths[j][::-1])
            cur = starts[j]
    return out


def join_touching(paths, tol):
    """Paths in drawing order -> the same, with each one that starts where the last one ended (within
    tol) carried on from it instead of being a new stroke (a lift and a landing)."""
    out = []
    for p in paths:
        if out and len(p) and np.hypot(*(p[0] - out[-1][-1])) <= tol:
            out[-1] = np.vstack([out[-1], p[1:]])
        else:
            out.append(p)
    return out


# --------------------------------------------------------------------------- #
# Colouring in: flat areas (a colour picked from the picture) filled, not shaded
# --------------------------------------------------------------------------- #
FILL_MODES = ("neat", "contour_fill", "scrub")


def _disc(r):
    r = max(1, int(round(r)))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def _rows_joined(segs, mask, gap, always=False):
    """Hatch rows (in row order) -> back-and-forth strokes: a row carries on into the next when its near
    end is close (and, unless always, the turn stays inside the area)."""
    out, cur = [], None
    for sg in segs:
        if cur is not None:
            a, b = sg, sg[::-1]
            sg = a if np.hypot(*(a[0] - cur[-1])) <= np.hypot(*(b[0] - cur[-1])) else b
            if np.hypot(*(sg[0] - cur[-1])) <= gap:
                ok = always
                if not ok:
                    t = np.linspace(0, 1, 7)[1:-1, None]
                    mid = np.round(cur[-1] + t * (sg[0] - cur[-1])).astype(int)
                    ok = all(0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and mask[y, x] for x, y in mid)
                if ok:
                    cur = np.vstack([cur, sg])
                    continue
            out.append(cur)
        cur = sg
    if cur is not None:
        out.append(cur)
    return out


def _rings(region, step):
    """Contour fill: the area's edge, then rings stepping inward, joined into spirals where they can
    be (the pen stays down) -> polylines, px."""
    out = []
    k = 0
    cur = region.copy()
    rings = []                                   # per depth: list of closed polylines
    while cur.any() and k < 400:
        cs, _ = cv2.findContours(cur, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        ring = []
        for c in cs:
            if len(c) < 4:
                continue
            c = cv2.approxPolyDP(c, 0.6, True)[:, 0, :].astype(float)
            ring.append(np.vstack([c, c[:1]]))
        rings.append(ring)
        cur = cv2.erode(cur, _disc(step / 2.0), iterations=1)
        cur = cv2.erode(cur, _disc(step / 2.0), iterations=1)
        k += 1
    # join each ring to the next one in (start it at the point nearest where the last one ended)
    pending = [r for ring in rings for r in ring]
    while pending:
        path = pending.pop(0)
        while True:
            end = path[-1]
            best, bi, bj = None, -1, -1
            for i, q in enumerate(pending[:60]):
                d = np.hypot(*(q[:-1] - end).T)
                j = int(np.argmin(d))
                if d[j] <= step * 1.8 and (best is None or d[j] < best):
                    best, bi, bj = d[j], i, j
            if bi < 0:
                break
            q = pending.pop(bi)
            q = np.vstack([q[bj:-1], q[:bj + 1]])          # the same ring, from the nearest point
            path = np.vstack([path, q])
        out.append(path)
    return out


def _wobble(p, amp, step, seed):
    """A scribble's hand: resample every `step` px and push each point sideways a little."""
    if len(p) < 2 or amp <= 0:
        return p
    d = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
    n = max(2, int(d[-1] / step))
    t = np.linspace(0, d[-1], n)
    q = np.column_stack([np.interp(t, d, p[:, 0]), np.interp(t, d, p[:, 1])])
    tang = np.gradient(q, axis=0)
    nrm = np.column_stack([-tang[:, 1], tang[:, 0]])
    nrm /= np.maximum(np.hypot(*nrm.T), 1e-9)[:, None]
    rng = np.random.default_rng(seed)
    off = np.convolve(rng.normal(0, 1, n), np.ones(5) / 5, "same")[:n] * amp
    return q + nrm * off[:, None]


def _by_patch(segs, mask):
    """Hatch segments grouped by which separate patch (letter, box) of mask they're in, each group in
    row order: joining rows then stays within a patch instead of hopping between them."""
    n, lab = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    groups = {}
    for sg in segs:
        m = np.round((sg[0] + sg[-1]) / 2).astype(int)
        x, y = min(max(m[0], 0), lab.shape[1] - 1), min(max(m[1], 0), lab.shape[0] - 1)
        groups.setdefault(int(lab[y, x]), []).append(sg)
    return list(groups.values())


def _inside(mask, a, b):
    """Does the straight line a -> b (px) stay on mask?"""
    n = int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]))) + 2
    t = np.linspace(0.0, 1.0, n)[:, None]
    q = np.round(np.asarray(a, float) + t * (np.asarray(b, float) - np.asarray(a, float))).astype(int)
    h, w = mask.shape
    if (q[:, 0] < 0).any() or (q[:, 1] < 0).any() or (q[:, 0] >= w).any() or (q[:, 1] >= h).any():
        return False
    return bool(mask[q[:, 1], q[:, 0]].all())


def _zigzag(body, region, sp, angle, one_way=False, interleave=False):
    """Rows across body, sp px apart at angle (deg), joined back and forth into chains: a row carries on
    into the one below it where the turn is short and stays on region. Rows that split round a gap or
    join up again start new chains (each part of a shape is filled on its own), so the pen never
    hops between them mid-fill. -> [(polyline px, pass)] (pass: 0, or 0/1 for alternate rows)."""
    h, w = body.shape
    diag = int(math.hypot(h, w)) + 4
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    M[0, 2] += diag / 2.0 - w / 2.0
    M[1, 2] += diag / 2.0 - h / 2.0
    rb = cv2.warpAffine(body.astype(np.float32), M, (diag, diag), flags=cv2.INTER_LINEAR) > 0.5
    rr = cv2.warpAffine(region.astype(np.float32), M, (diag, diag), flags=cv2.INTER_LINEAR) > 0.5
    Minv = cv2.invertAffineTransform(M)
    filled = np.nonzero(rb.any(axis=1))[0]
    if not len(filled):
        return []
    y0, y1 = float(filled[0]), float(filled[-1])
    n = max(1, int(math.ceil((y1 - y0) / sp)))           # rows from edge to edge, at most sp apart
    ys = [y0 + (y1 - y0) * k / n for k in range(n + 1)] if y1 > y0 else [y0]
    done, active = [], []                                # chain: {"pts", "run", "y", "right": ended at the run's right end}
    for k, y in enumerate(ys):
        row = rb[int(round(y))]
        d = np.diff(np.concatenate([[0], row.view(np.int8), [0]]))
        runs = list(zip(np.nonzero(d == 1)[0].astype(float), (np.nonzero(d == -1)[0] - 1).astype(float)))
        if one_way or interleave:
            done += [{"pts": [(a, y), (b, y)], "pass": k % 2 if interleave else 0} for a, b in runs]
            continue
        cand = []
        for ci, c in enumerate(active):
            ex = c["run"][1] if c["right"] else c["run"][0]
            for ri, (a, b) in enumerate(runs):
                bx = b if c["right"] else a
                dist = math.hypot(bx - ex, y - c["y"])
                if dist <= 8.0 * sp and _inside(rr, (ex, c["y"]), (bx, y)):
                    cand.append((dist, ci, ri))
        cand.sort()
        took_c, took_r, nxt = set(), {}, []
        for dist, ci, ri in cand:
            if ci not in took_c and ri not in took_r:
                took_c.add(ci)
                took_r[ri] = ci
        for ci, c in enumerate(active):
            if ci not in took_c:
                done.append({"pts": c["pts"], "pass": 0})
        for ri, (a, b) in enumerate(runs):
            if ri in took_r:
                c = active[took_r[ri]]
                c["pts"] += [(b, y), (a, y)] if c["right"] else [(a, y), (b, y)]
                c["right"] = not c["right"]
                c["run"], c["y"] = (a, b), y
                nxt.append(c)
            else:
                nxt.append({"pts": [(a, y), (b, y)], "run": (a, b), "y": y, "right": True})
        active = nxt
    done += [{"pts": c["pts"], "pass": 0} for c in active]
    out = []
    for c in done:
        q = np.asarray(c["pts"], float)
        out.append(((Minv[:, :2] @ q.T).T + Minv[:, 2], c["pass"]))
    return out


def _order_patch(pieces, start, region, sp, one_way=False, join=True):
    """One patch's pieces [(polyline, pass, closed)] -> strokes in drawing order, starting near start:
    each pass in turn, the nearest piece next (turned round, or a loop started anywhere, to begin where
    the pen is). The pen stays down into the next piece when that's a short step across the colour."""
    strokes, cur = [], np.asarray(start, float)
    for ps in sorted({pc[1] for pc in pieces}):
        left = [pc for pc in pieces if pc[1] == ps]
        while left:
            best, bi, how = None, 0, None
            for i, (q, _, closed) in enumerate(left):
                if closed:
                    dd = np.hypot(*(q[:-1] - cur).T)
                    j = int(np.argmin(dd))
                    cand = [(dd[j], ("loop", j))]
                else:
                    cand = [(math.hypot(*(q[0] - cur)), ("fwd", 0))]
                    if not one_way:
                        cand.append((math.hypot(*(q[-1] - cur)), ("rev", 0)))
                for dv, hw in cand:
                    if best is None or dv < best:
                        best, bi, how = dv, i, hw
            q, _, closed = left.pop(bi)
            if how[0] == "rev":
                q = q[::-1]
            elif how[0] == "loop":
                j = how[1]
                q = np.vstack([q[j:-1], q[:j + 1]])
            if join and strokes and best <= 2.0 * sp and _inside(region, strokes[-1][-1], q[0]):
                strokes[-1] = np.vstack([strokes[-1], q])          # carry on without lifting
            else:
                strokes.append(q)
            cur = strokes[-1][-1]
    return strokes, cur


def _tour(points, start):
    """An order to visit points (Nx2) from start: nearest first, then untangled (2-opt), so the pen
    doesn't leave far-off patches until last and cross the page for them."""
    pts = np.asarray(points, float)
    n = len(pts)
    if n <= 1:
        return list(range(n))
    left, cur, order = set(range(n)), np.asarray(start, float), []
    while left:
        idx = np.fromiter(left, int)
        i = int(idx[np.argmin(np.hypot(*(pts[idx] - cur).T))])
        order.append(i)
        left.discard(i)
        cur = pts[i]
    order = np.array(order)
    seq = np.vstack([np.asarray(start, float)[None], pts[order]])   # seq[0] is the start (fixed)
    for _ in range(60):
        better = False
        for i in range(1, n):                       # reverse seq[i..j]
            a = seq[i - 1]
            j = np.arange(i + 1, n + 1)
            nxt = np.vstack([seq[2:], seq[-1:]])[j - 1]               # the point after j (none at the end)
            last = j == n
            old = np.hypot(*(seq[i] - a)) + np.where(last, 0.0, np.hypot(*(seq[j] - nxt).T))
            new = np.hypot(*(seq[j] - a).T) + np.where(last, 0.0, np.hypot(*(seq[i] - nxt).T))
            gain = old - new
            k = int(np.argmax(gain))
            if gain[k] > 1e-6:
                jj = j[k]
                seq[i:jj + 1] = seq[i:jj + 1][::-1].copy()
                order[i - 1:jj] = order[i - 1:jj][::-1].copy()
                better = True
        # or-opt: take one stop out and put it back where it costs least
        for i in range(1, n + 1):
            prv, cur_ = seq[i - 1], seq[i]
            nx = seq[i + 1] if i < n else None
            out_gain = np.hypot(*(cur_ - prv)) + (np.hypot(*(nx - cur_)) - np.hypot(*(nx - prv)) if nx is not None else 0.0)
            rest = np.delete(seq, i, axis=0)
            ro = np.delete(order, i - 1)
            a_, b_ = rest[:-1], rest[1:]
            ins = np.hypot(*(a_ - cur_).T) + np.hypot(*(b_ - cur_).T) - np.hypot(*(b_ - a_).T)
            ins = np.append(ins, np.hypot(*(rest[-1] - cur_)))          # or at the very end
            k = int(np.argmin(ins))
            if ins[k] < out_gain - 1e-6:
                seq = np.insert(rest, k + 1, cur_, axis=0)
                order = np.insert(ro, k, order[i - 1])
                better = True
        if not better:
            break
    return [int(i) for i in order]


def _upsample(gray, box, f):
    """The default fine map: the picture's grey, smoothly enlarged f times (box: x0, y0, x1, y1 px)."""
    x0, y0, x1, y1 = box
    g = cv2.GaussianBlur(gray[y0:y1, x0:x1].astype(np.float32), (0, 0), 0.5)     # round off the pixels' corners
    return cv2.resize(g, ((x1 - x0) * f, (y1 - y0) * f), interpolation=cv2.INTER_LINEAR) < 128


FINE_MAX_PX = 12_000_000          # at most this many fine pixels for one patch


def fill_paths(gray, mode, pen_px, spacing_px, edge_px, angle=45.0, thin="line", one_way=False, interleave=False,
               join_px=0.0, fine=None, scale=1, auto_angle=False, outline=True, cross=False, pattern="lines",
               edge_drawn=False):
    """Colour in the dark part of gray (a picked colour's areas) -> polylines, px, in drawing order.
    neat          rows packed at the pen's line, back and forth, plus one pass round the inside of the edge
    contour_fill  rings following the shape inward, joined into spirals (few pen landings)
    scrub         a loose back-and-forth scribble that runs over the edges by edge_px
    edge_px:  where the colour stops: < 0 inside the edge by that much, 0 on it, > 0 over it.
    thin:     "line": parts too thin for the pen get one line down their middle; "skip": left out;
              "cover": whatever the strokes (and the edge, if edge_drawn) still leave bare gets a line
              down its middle (a narrow tip, a corner the rows miss), even if its ink spills over the edge.
    pattern:  neat: "lines" (back and forth), "waves" or "zigzag" (the rows bent), "dots" (a grid of taps).
    edge_drawn: neat: an outline is drawn along the edge anyway (a PDF's own): it counts as cover.
    join_px:  scrubbing: patches closer than this are scrubbed as one (one scribble across the gaps, so
              neighbouring letters aren't each scrubbed over the other's edge).
    outline:  neat: the pass round the inside of the edge (left out for infill: the edge is drawn already).
    cross:    neat: a second set of rows across the first (a grid).
    auto_angle: neat: each patch's rows at whichever of four angles (from angle) fill it in the fewest strokes.
    scale:    neat and contour work each patch (letter, box) `scale` times finer than the picture, so
              edges are followed closer than the pen's width; fine([(x0, y0, x1, y1, f)]) -> the patches'
              areas that much finer (a PDF's own shapes); else the picture's grey, enlarged smoothly.
    Each patch is finished before the next, and patches are visited in a short tour."""
    region = (gray < 128).astype(np.uint8)
    if not region.any():
        return []
    if mode == "scrub":
        body = cv2.dilate(region, _disc(edge_px)) if edge_px > 0.5 else \
            cv2.erode(region, _disc(-edge_px)) if edge_px < -0.5 else region
        if join_px > 0.5:                      # close the gaps between near patches: one patch, one scribble
            body = cv2.morphologyEx(body, cv2.MORPH_CLOSE, _disc(join_px / 2))
        segs = hatch_paths((255 - body * 255).astype(np.uint8), spacing_px, 1, 0, min_run=1, angle=angle - 45.0,
                           join=False)
        # extend each row past its ends a little, as a hand does, then one long scribble per patch
        ext = []
        for sg in segs:
            v = sg[-1] - sg[0]
            n = max(np.hypot(*v), 1e-6)
            o = v / n * min(spacing_px * 0.8, n * 0.25)
            ext.append(np.vstack([sg[0] - o, sg[-1] + o]))
        scribbles = []
        for grp in _by_patch(ext, body):
            # within a patch the pen just carries on into the next row, however ragged the ends: one scribble
            for p in _rows_joined(grp, body, float("inf"), always=True):
                scribbles.append(_wobble(p, spacing_px * 0.18, max(2.0, spacing_px * 0.7), len(scribbles) + 7))
        out, cur = [], np.zeros(2)
        for i in _tour([q.mean(axis=0) for q in scribbles], cur):
            q = scribbles[i]
            if not one_way and np.hypot(*(q[-1] - cur)) < np.hypot(*(q[0] - cur)):
                q = q[::-1]
            out.append(q)
            cur = q[-1]
        return out
    # neat and contour: each patch on its own, finely
    n, lab, stats, _ = cv2.connectedComponentsWithStats(region, connectivity=8)
    H, W = region.shape
    pad = 2 + int(math.ceil(max(0.0, edge_px)))
    jobs = []
    for i in range(1, n):
        x, y, w, h = stats[i, :4]
        box = (max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad))
        bw, bh = box[2] - box[0], box[3] - box[1]
        f = max(1, min(int(scale), int(math.sqrt(FINE_MAX_PX / max(1, bw * bh)))))
        jobs.append((i, box, f))
    maps = fine([(*b, f) for _, b, f in jobs]) if fine else [None] * len(jobs)
    pieces_of = []
    for (i, box, f), m in zip(jobs, maps):
        x0, y0, x1, y1 = box
        if m is None:
            m = _upsample(gray, box, f)
        own = (lab[y0:y1, x0:x1] == i).astype(np.uint8)
        own = cv2.resize(own, (m.shape[1], m.shape[0]), interpolation=cv2.INTER_NEAREST)
        own = cv2.dilate(own, _disc(f)) if f > 1 else cv2.dilate(own, np.ones((3, 3), np.uint8))
        reg = (m & (own > 0)).astype(np.uint8)
        if not reg.any():
            continue
        pieces = _patch_pieces(reg, mode, pen_px * f, spacing_px * f, edge_px * f, angle, thin, one_way, interleave,
                               auto_angle, outline, cross, pattern, edge_drawn)
        if pieces:
            pieces_of.append((pieces, reg, f, box))
    out, cur = [], np.zeros(2)
    to_fine = lambda pt, f, box: (np.asarray(pt, float) + 0.5 - (box[0], box[1])) * f - 0.5
    to_coarse = lambda q, f, box: (q + 0.5) / f - 0.5 + (box[0], box[1])
    for k in _tour([to_coarse(np.mean(np.vstack([q for q, _, _ in pc[0]]), axis=0), pc[2], pc[3])
                    for pc in pieces_of], cur):
        pieces, reg, f, box = pieces_of[k]
        strokes, _ = _order_patch(pieces, to_fine(cur, f, box), reg, spacing_px * f, one_way,
                                  join=pattern != "dots")
        for q in strokes:
            out.append(to_coarse(q, f, box))
        cur = out[-1][-1]
    return out


def _patch_pieces(region, mode, pen_px, spacing_px, edge_px, angle, thin, one_way, interleave, auto_angle=False,
                  outline=True, cross=False, pattern="lines", edge_drawn=False):
    """One patch, at its fine scale -> [(polyline px, pass, closed)]."""
    if edge_px < -0.5:
        body = cv2.erode(region, _disc(-edge_px))
    elif edge_px > 0.5:
        body = cv2.dilate(region, _disc(edge_px))
    else:
        body = region
    pieces = []
    if body.any():
        if mode == "contour_fill":
            pieces += [(q, 0, False) for q in _rings(body, spacing_px)]
        elif pattern == "dots":
            pieces += [(q, 0, False) for q in _dots(body, spacing_px, angle)]
        elif pattern in ("waves", "zigzag"):
            rows = _zigzag(body, region, spacing_px, angle, one_way=True)
            pieces += [(q, 0, False) for r, _ in rows for q in _bend(r, body, spacing_px, pattern)]
        else:
            best = None
            for a in ([angle, angle + 45, angle + 90, angle + 135] if auto_angle else [angle]):
                rows = _zigzag(body, region, spacing_px, a, one_way, interleave)
                cost = len(rows) + (0 if a == angle else 0.5)          # strokes (the ink's own angle if it's a tie)
                if best is None or cost < best[0]:
                    best = (cost, rows, a)
            pieces += [(q, ps, False) for q, ps in best[1]]
        if mode != "contour_fill" and pattern == "lines" and cross:   # a grid: the same again, across (after the first)
            pieces += [(q, ps + 2, False) for q, ps in
                       _zigzag(body, region, spacing_px, best[2] + 90, one_way, interleave)]
        if mode != "contour_fill":
            last = 1 if interleave else 0
            cs, _ = cv2.findContours(body, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE) if outline else ([], None)
            for c in cs:                                   # then one pass round the inside of the edge
                if len(c) >= 4:
                    c = cv2.approxPolyDP(c, 0.5, True)[:, 0, :].astype(float)
                    pieces.append((np.vstack([c, c[:1]]), last, True))
    if thin == "cover":
        # what's still bare: a line down the middle of each bit big enough to show (twice: a line can
        # leave a smaller bit of its own)
        inner = cv2.erode(region, _disc(pen_px / 2)) if edge_drawn else region
        for _ in range(2):
            cov = _covered(region.shape, pieces, pen_px)
            gap = (region & (1 - cov) & inner).astype(np.uint8)
            gap = cv2.morphologyEx(gap, cv2.MORPH_OPEN, _disc(max(1.0, pen_px / 8)))
            if gap.sum() < 0.3 * pen_px * pen_px:
                break
            new = [(q if len(q) >= 2 else np.vstack([q[0] - (0.5, 0), q[0] + (0.5, 0)]), 9, False)
                   for q in centreline_paths((255 - gap * 255).astype(np.uint8), 0.0, 0.6, pen_px * 0.3,
                                             threshold=0.5) if len(q) >= 1]
            if not new:
                break
            pieces += new
    if thin == "line" and edge_px < -0.5:
        # what the pen couldn't get into (narrower than the pen): one line down the middle of it
        reach = cv2.dilate(body, _disc(-edge_px)) if body.any() else body
        left = (region & (1 - reach)).astype(np.uint8)
        left = cv2.morphologyEx(left, cv2.MORPH_OPEN, _disc(max(1.0, -edge_px / 3)))
        if left.any():
            # (a black-and-white mask: the automatic ink threshold can't be trusted on two levels; use the middle)
            pieces += [(q, 0, False) for q in centreline_paths((255 - left * 255).astype(np.uint8), 0.0, 0.6,
                                                                 pen_px, threshold=0.5) if len(q) >= 2]
    return pieces


def _covered(shape, pieces, pen_px):
    """Where the pieces' ink goes (a round nib pen_px wide) -> 0/1 mask."""
    m = np.zeros(shape, np.uint8)
    t = max(1, int(round(pen_px)))
    for q, _, closed in pieces:
        pts = np.round(np.asarray(q, float)).astype(np.int32)
        if len(pts) == 1 or not np.any(pts != pts[0]):
            cv2.circle(m, tuple(int(v) for v in pts[0]), max(1, t // 2), 1, -1)
        else:
            cv2.polylines(m, [pts.reshape(-1, 1, 2)], bool(closed), 1, t, cv2.LINE_8)
    return m


def _dots(body, sp, angle):
    """A grid of taps sp px apart (rows offset half a step: a hexagonal grid), on body -> [2x2]."""
    h, w = body.shape
    a = math.radians(angle)
    u, v = np.array([math.cos(a), math.sin(a)]), np.array([-math.sin(a), math.cos(a)])
    c = np.array([w / 2.0, h / 2.0])
    r = math.hypot(w, h) / 2 + sp
    rowh = sp * math.sqrt(3) / 2
    out = []
    for j in range(-int(r / rowh) - 1, int(r / rowh) + 2):
        off = (j % 2) * sp / 2
        i = np.arange(-int(r / sp) - 1, int(r / sp) + 2)
        p = c + np.outer(i * sp + off, u) + j * rowh * v
        x, y = np.round(p[:, 0]).astype(int), np.round(p[:, 1]).astype(int)
        ok = (x >= 0) & (y >= 0) & (x < w) & (y < h)
        ok[ok] = body[y[ok], x[ok]] > 0
        d = np.array([max(0.2, 0.05 * sp), 0.0])       # a tap: the pen down and up, barely moving
        out += [np.vstack([p[k] - d, p[k] + d]) for k in np.flatnonzero(ok)]
    return out


def _bend(row, body, sp, how):
    """A straight row, bent into waves or a zigzag across its line (half a row's spacing either side,
    a wave every 4 rows' worth), kept on body: it's cut where it would leave it -> [polylines]."""
    a, b = np.asarray(row[0], float), np.asarray(row[-1], float)
    L = math.hypot(*(b - a))
    if L < 1:
        return [np.vstack([a, b])]
    d = (b - a) / L
    n = np.array([-d[1], d[0]])
    lam, amp = 4.0 * sp, 0.45 * sp
    # phase from where the row is along its own line, so neighbouring rows bend together
    s0 = float(a @ d)
    step = max(0.5, lam / 24) if how == "waves" else lam / 4
    s = np.arange(0.0, L + step, step)
    s[-1] = min(s[-1], L)
    ph = (s + s0) / lam
    off = amp * (np.sin(2 * math.pi * ph) if how == "waves" else 4 * np.abs(ph - np.floor(ph + 0.5)) - 1)
    p = a + np.outer(s, d) + np.outer(off, n)
    h, w = body.shape
    x, y = np.round(p[:, 0]).astype(int), np.round(p[:, 1]).astype(int)
    ok = (x >= 0) & (y >= 0) & (x < w) & (y < h)
    ok[ok] = body[y[ok], x[ok]] > 0
    out = []
    for i in np.flatnonzero(np.diff(np.concatenate([[0], ok.astype(np.int8), [0]]))).reshape(-1, 2):
        if i[1] - i[0] >= 2:
            out.append(p[i[0]:i[1]])
    return out


# --------------------------------------------------------------------------- #
# One line: the whole picture as a single unbroken pen stroke ("TSP art")
# --------------------------------------------------------------------------- #
ONELINE_MAX_POINTS = 60000      # the tour is improved in Python: past this it gets slow (spacing is raised)


ONELINE_GAMMA = 2.0             # points per area follow darkness to this power (see _stipple)


def _stipple(dark, spacing_px, max_points, seed=1, iters=10, gamma=None):
    """Points spread over the picture, more of them where it's darker. In theory the line through n
    points an area holds is about sqrt(n) long, so for ink to follow darkness n would follow it
    squared. That (ONELINE_GAMMA) also keeps the light parts light, so the subject stands out.
    Started at random, then moved towards the (weighted) centres of their own Voronoi cells a few
    times (Lloyd's method), which spaces them evenly. -> Nx2 float array, pixels."""
    # points live on pixels while they're spaced out: work at least 4 pixels apart (up to ~8 Mpx)
    f = max(1, min(int(math.ceil(4.0 / spacing_px)), int((8e6 / dark.size) ** 0.5)))
    if f > 1:
        dark = cv2.resize(dark, None, fx=f, fy=f, interpolation=cv2.INTER_LINEAR)
        spacing_px *= f
    h, w = dark.shape
    want = dark ** (ONELINE_GAMMA if gamma is None else gamma)
    want[dark < 0.06] = 0                         # paper stays paper: no points in the near-white
    n = int(want.sum() / (spacing_px * spacing_px * 0.87))
    n = min(n, max_points)
    if n < 3:
        return np.zeros((0, 2), np.float32)
    rng = np.random.default_rng(seed)
    flat = want.ravel() / want.sum()
    idx = rng.choice(flat.size, size=n, replace=False, p=flat)
    pts = np.stack([idx % w, idx // w], 1).astype(np.float64) + rng.random((n, 2))
    # A centroidal Voronoi spacing puts points at a density of about the square root of the weight
    # (Gersho), so weigh by the square of where they're wanted.
    wt = (want * want).ravel()
    ys, xs = np.indices((h, w))
    xs, ys = xs.ravel().astype(np.float64), ys.ravel().astype(np.float64)
    for _ in range(iters):
        seeds = np.ones((h, w), np.uint8)
        ix = np.clip(pts[:, 0].astype(int), 0, w - 1)
        iy = np.clip(pts[:, 1].astype(int), 0, h - 1)
        seeds[iy, ix] = 0
        # every pixel's nearest point: the labels count the zero pixels in scan order
        _, lab = cv2.distanceTransformWithLabels(seeds, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
        order = np.flatnonzero(seeds.ravel() == 0)              # label k+1 is the k-th seed pixel
        lab = lab.ravel() - 1
        m = np.bincount(lab, wt, len(order))
        cx = np.bincount(lab, wt * xs, len(order))
        cy = np.bincount(lab, wt * ys, len(order))
        ok = m > 1e-12
        new = np.stack([cx[ok] / m[ok] + 0.5, cy[ok] / m[ok] + 0.5], 1)
        pts = new                       # points that landed on the same pixel merged: a few fewer
    return np.unique((pts / f).astype(np.float32), axis=0)


def _neighbours(pts, w, h):
    """Each point's Delaunay neighbours: the only links a short, uncrossed tour needs to consider.
    pts must be distinct (float32)."""
    pts = np.ascontiguousarray(pts, np.float32)
    sub = cv2.Subdiv2D((-2, -2, int(w) + 4, int(h) + 4))
    sub.insert([(float(x), float(y)) for x, y in pts])
    e = np.asarray(sub.getEdgeList(), np.float32).reshape(-1, 4)
    # find each end among the points by its exact float32 bits (the subdivision keeps them as given)
    bits = lambda xy: (xy[:, 0].view(np.uint32).astype(np.uint64) << np.uint64(32)) | xy[:, 1].view(np.uint32)
    key = bits(pts)
    order = np.argsort(key)
    sk = key[order]

    def find(xy):
        k = bits(np.ascontiguousarray(xy))
        i = np.clip(np.searchsorted(sk, k), 0, len(sk) - 1)
        return np.where(sk[i] == k, order[i], -1)
    a, b = find(e[:, :2]), find(e[:, 2:])
    ok = (a >= 0) & (b >= 0) & (a != b)
    src = np.concatenate([a[ok], b[ok]])
    dst = np.concatenate([b[ok], a[ok]])
    pair = np.unique(src * len(pts) + dst)                    # each link once each way round
    src, dst = pair // len(pts), pair % len(pts)
    cuts = np.searchsorted(src, np.arange(1, len(pts)))
    return [x.tolist() for x in np.split(dst, cuts)]


def _hilbert_order(pts, size):
    """Indices of pts along a Hilbert curve: a fair first tour, since it keeps near points near."""
    order = 1 << max(1, int(math.ceil(math.log2(max(size, 2)))))
    x = np.clip(pts[:, 0].astype(np.int64), 0, order - 1)
    y = np.clip(pts[:, 1].astype(np.int64), 0, order - 1)
    d = np.zeros(len(pts), np.int64)
    s = order // 2
    while s > 0:
        rx = (x & s) > 0
        ry = (y & s) > 0
        d += s * s * ((3 * rx) ^ ry)
        flip = ~ry
        swap_x = np.where(flip & rx, s - 1 - x, x)
        swap_y = np.where(flip & rx, s - 1 - y, y)
        x, y = np.where(flip, swap_y, swap_x), np.where(flip, swap_x, swap_y)
        s //= 2
    return np.argsort(d, kind="stable")


def _two_opt(pts, tour, nbrs, passes=6):
    """2-opt on neighbour lists with don't-look bits: wherever two links of the tour cross (or could
    be swapped for two shorter ones between neighbours), reverse the stretch between them. Removing
    crossings is what makes the line read as one calm stroke rather than a tangle."""
    n = len(tour)
    X, Y = pts[:, 0].tolist(), pts[:, 1].tolist()
    pos = np.empty(n, np.int64)
    pos[tour] = np.arange(n)
    t = tour.copy()
    look = [True] * n
    stack = list(range(n))

    def dist(a, b):
        return math.hypot(X[a] - X[b], Y[a] - Y[b])

    budget = passes * n
    while stack and budget > 0:
        a = stack.pop()
        if not look[a]:
            continue
        look[a] = False
        budget -= 1
        for direction in (1, -1):
            pa = int(pos[a])
            an = int(t[(pa + direction) % n])            # a's neighbour on the tour, this way round
            d_a = dist(a, an)
            improved = False
            for c in nbrs[a]:
                d_ac = dist(a, c)
                if d_ac >= d_a:
                    continue
                pc = int(pos[c])
                cn = int(t[(pc + direction) % n])
                if cn == a or c == an:
                    continue
                gain = d_a + dist(c, cn) - d_ac - dist(an, cn)
                if gain > 1e-9:
                    # new links a-c and an-cn. Seen going forwards the two old links are x->x' and
                    # y->y'; the stretch x'..y is reversed (or y'..x, the same loop the other way)
                    px, py = (pa, pc) if direction == 1 else (int(pos[an]), int(pos[cn]))
                    i, j = (px + 1, py) if px < py else (py + 1, px)
                    if i < j:
                        seg = t[i:j + 1][::-1].copy()
                        t[i:j + 1] = seg
                        pos[seg] = np.arange(i, j + 1)
                    for v in (a, an, c, cn):
                        if not look[v]:
                            look[v] = True
                            stack.append(v)
                    improved = True
                    break
            if improved:
                break
    return t


def _catmull(p, step):
    """A smooth curve through every point (centripetal Catmull-Rom), sampled about every `step`.
    Every segment at once, in numpy: a loop per segment took half of One line's time."""
    if len(p) < 3:
        return p
    q = np.vstack([p[0] * 2 - p[1], p, p[-1] * 2 - p[-2]]).astype(np.float64)
    p0, p1, p2, p3 = q[:-3], q[1:-2], q[2:-1], q[3:]            # one row per segment p1 -> p2
    knot = lambda a, b: np.maximum(np.hypot(*(b - a).T), 1e-6) ** 0.5
    seg = np.hypot(*(p2 - p1).T)
    m = np.maximum(1, np.ceil(seg / step).astype(np.int64))      # samples in each segment
    k = np.repeat(np.arange(len(m)), m)                          # the segment each sample is in
    j = np.arange(len(k)) - np.repeat(np.cumsum(m) - m, m) + 1   # 1..m within its segment
    t1 = knot(p0, p1)[k]
    t2 = t1 + knot(p1, p2)[k]
    t3 = t2 + knot(p2, p3)[k]
    tt = (t1 + (t2 - t1) * j / m[k])[:, None]
    t0, t1, t2, t3 = 0.0, t1[:, None], t2[:, None], t3[:, None]
    P0, P1, P2, P3 = p0[k], p1[k], p2[k], p3[k]
    a1 = (t1 - tt) / (t1 - t0) * P0 + (tt - t0) / (t1 - t0) * P1
    a2 = (t2 - tt) / (t2 - t1) * P1 + (tt - t1) / (t2 - t1) * P2
    a3 = (t3 - tt) / (t3 - t2) * P2 + (tt - t2) / (t3 - t2) * P3
    b1 = (t2 - tt) / (t2 - t0) * a1 + (tt - t0) / (t2 - t0) * a2
    b2 = (t3 - tt) / (t3 - t1) * a2 + (tt - t1) / (t3 - t1) * a3
    return np.vstack([q[1:2], (t2 - tt) / (t2 - t1) * b1 + (tt - t1) / (t2 - t1) * b2])


def _blank_jumps(p, dark, spacing_px):
    """Indices i where the link p[i] -> p[i+1] is a long jump over blank paper: much longer than the
    spacing, and mostly over the near-white where no points go. Those are where a line drawn in one
    go has to cross nothing to reach a separate part (a footballer and his ball)."""
    h, w = dark.shape
    d = np.diff(p, axis=0)
    L = np.hypot(d[:, 0], d[:, 1])
    out = []
    for i in np.flatnonzero(L > 6 * spacing_px):
        k = int(L[i]) + 1
        t = np.linspace(0, 1, k)[:, None]
        q = p[i] + t * d[i]
        xs = np.clip(q[:, 0].astype(int), 0, w - 1)
        ys = np.clip(q[:, 1].astype(int), 0, h - 1)
        if np.mean(dark[ys, xs] < 0.06) > 0.5:
            out.append(int(i))
    return out


def oneline_paths(gray, spacing_px, blur, step_px, max_points=ONELINE_MAX_POINTS, smooth=True, lifts=False):
    """The picture as ONE continuous line ("TSP art"): points packed densely where it's dark, joined
    into a single short tour that doesn't cross itself, cut open at its longest link, started at the
    left, and drawn as a smooth curve. -> [Nx2 path] in pixels (one path, or none).
    lifts: the pen comes up for the long jumps over blank paper instead (see _blank_jumps), so
    separate parts are each one line, with no stray line between them."""
    dark = _dark_map(gray, blur).astype(np.float64)
    h, w = dark.shape
    pts = _stipple(dark, spacing_px, max_points)
    n = len(pts)
    if n < 3:
        return []
    tour = _hilbert_order(pts, max(w, h))
    tour = _two_opt(pts, tour, _neighbours(pts, w, h))
    p = pts[tour].astype(np.float64)
    # open the loop where it jumps furthest (usually across blank paper), and start at the left
    gaps = np.hypot(*(np.roll(p, -1, 0) - p).T)
    k = int(np.argmax(gaps))
    p = np.roll(p, -(k + 1), 0)
    if p[-1, 0] < p[0, 0]:
        p = p[::-1]
    pieces = [p]
    if lifts:
        cuts = _blank_jumps(p, dark, spacing_px)
        pieces = [q for q in np.split(p, [i + 1 for i in cuts]) if len(q) >= 2]
    return [_catmull(q, step_px) if smooth else q for q in pieces]


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def build_paths(gray, width, height, mode="hatch", margin=0.0, pen=0.5, levels=4,
                layers=3, spacing=None, blur=1.5, simplify=1.0, min_len=2.0,
                amplitude=None, center_mm=None, angle=0.0, threshold=None, one_way=False, interleave=False,
                edge=None, thin="line", join=None, fine=None, auto_angle=False, fill_outline=True, cross=False,
                fill_pattern="lines", edge_drawn=False):
    """Image -> ordered list of Nx2 paths in mm (origin top-left, Y down).
    center_mm: point (drawing coords, mm) the radial mode's arcs are centred on - i.e. where
    the fixed motor is. Also returns the px->mm transform so a GUI can overlay the source image."""
    h_px, w_px = gray.shape
    aw, ah = width - 2 * margin, height - 2 * margin
    s = min(aw / w_px, ah / h_px)               # mm per px
    ox = margin + (aw - w_px * s) / 2
    oy = margin + (ah - h_px * s) / 2
    pen_px = pen / s
    spacing_mm = spacing if spacing else pen * (4 if mode == "halftone" else 2)
    amp_mm = amplitude if amplitude is not None else spacing_mm * 0.75
    paths, keep_all, in_order = [], False, False
    measured = {}
    if mode in ("contour", "both"):
        paths += contour_paths(gray, levels, blur, simplify)
    if mode in ("hatch", "both"):
        paths += hatch_paths(gray, spacing_mm / s, layers, blur, min_run=1.0 / s, angle=angle, interleave=interleave,
                             join=not one_way)
        if interleave and mode == "hatch":
            in_order = True                      # rows stay apart in time: don't let the solver regroup them
    if mode == "halftone":
        paths += halftone_paths(gray, spacing_mm / s, pen_px, blur, angle_deg=45.0 + angle)
        keep_all = True                          # tiny dots must not be filtered; already ordered
    if mode in FILL_MODES:
        # colouring in: rows at the pen's line (neat, rings), looser for a scribble; edge in mm
        sp = spacing if spacing else pen * (1.3 if mode == "scrub" else 0.85)
        e = edge if edge is not None else (1.0 if mode == "scrub" else -pen / 2)
        j = join if join is not None else (max(3.0, 2 * pen) if mode == "scrub" else 0.0)
        # neat and contour work finely enough that a pixel is at most a quarter of the pen's line
        scale = max(1, min(12, int(math.ceil(4.0 / max(pen_px, 1e-6)))))
        paths += fill_paths(gray, mode, pen_px, sp / s, e / s, angle=45.0 + angle, thin=thin, one_way=one_way,
                            interleave=interleave, join_px=j / s, fine=fine, scale=scale,
                            auto_angle=auto_angle, outline=fill_outline, cross=cross, pattern=fill_pattern,
                            edge_drawn=edge_drawn)
        in_order = True                          # already in order: patch by patch, on a short tour
    if mode == "centreline":
        paths += centreline_paths(gray, blur, simplify, min_len / s, threshold, measured)
        keep_all = True                          # already filtered (short marks of their own are kept)
    if mode in ("oneline", "oneline_lifts"):
        # spacing: how far apart the points are where it's darkest (the line is about that far from itself)
        sp = spacing if spacing else max(0.5, pen * 1.3)
        paths += oneline_paths(gray, sp / s, blur, step_px=0.5 / s, lifts=mode == "oneline_lifts")
        keep_all = True                          # already in order (one path, or a few along one tour)
    if mode == "fuzz":
        paths += fuzz_paths(gray, spacing_mm / s, amp_mm / s, pen_px, blur, one_way=one_way)
        in_order = True                          # already in row order; don't let a solver hop rows
    if mode == "radial":
        if center_mm is None:
            raise ValueError("radial mode needs center_mm (position of the fixed motor)")
        c = ((center_mm[0] - ox) / s, (center_mm[1] - oy) / s)
        paths += fuzz_paths(gray, spacing_mm / s, amp_mm / s, pen_px, blur, center=c,
                            chord_px=max(2.0, 3.0 / s), one_way=one_way)
        in_order = True
    mm = []
    for p in paths:
        q = (p + 0.5) * s + [ox, oy]           # pixel i covers i..i+1: its centre is i + 0.5
        # colouring in keeps short rows, and taps (dots, a line through a gap too small for one)
        if keep_all or mode in FILL_MODES or path_length(q) >= min_len:
            mm.append(q)
    if mode == "centreline":
        mm = order_paths(mm)
    xf = dict(s=s, ox=ox, oy=oy, w_px=w_px, h_px=h_px)
    if "stroke_px" in measured:
        xf["stroke_mm"] = measured["stroke_px"] * s
    if not (keep_all or in_order):
        # one stroke ending where the next begins (within a fraction of the line): don't lift between them
        mm = join_touching(order_paths(mm, reverse=not one_way), min(0.1, pen * 0.25))
    return mm, xf


def program_ops(paths, speed, travel):
    """Paths -> list of op tuples: ('G0',x,y,f) ('G1',x,y,f) ('M3',) ('M5',) ('G90',).
    speed (drawing) and travel (pen up) are mm/s; f in the ops is G-code's F, mm/min."""
    r = lambda v: round(float(v), 2)
    feed, travel = int(round(float(speed) * 60)), int(round(float(travel) * 60))
    ops = [("G90",), ("M5",)]
    for p in paths:
        if len(p) < 2:
            continue
        ops.append(("G0", r(p[0, 0]), r(p[0, 1]), travel))
        ops.append(("M3",))
        for x, y in p[1:]:
            ops.append(("G1", r(x), r(y), feed))
        ops.append(("M5",))
    ops.append(("G0", 0.0, 0.0, travel))
    ops.append(("M5",))
    return ops


def op_text(op):
    if op[0] in ("G0", "G1"):
        return f"{op[0]} X{op[1]:.2f} Y{op[2]:.2f} F{op[3]}"
    return op[0]


def write_gcode(ops, fname, note=""):
    with open(fname, "w") as f:
        f.write(f"; generated by img2gcode.py  {note}\n")
        for op in ops:
            f.write(op_text(op) + "\n")


def write_preview(paths, w_mm, h_mm, fname, scale=3):
    W, H = int(w_mm * scale), int(h_mm * scale)
    img = np.full((H, W, 3), 255, np.uint8)
    for p in paths:
        pts = (p * scale).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(img, [pts], False, (20, 20, 20), 1, cv2.LINE_AA)
    cv2.imwrite(fname, img)


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("-o", "--out", default="out.gcode")
    ap.add_argument("--width", type=float, required=True, help="drawing area width, mm")
    ap.add_argument("--height", type=float, required=True, help="drawing area height, mm")
    ap.add_argument("--mode", choices=["hatch", "contour", "both", "halftone", "fuzz", "radial", "centreline", "oneline", "oneline_lifts"], default="hatch")
    ap.add_argument("--margin", type=float, default=0, help="blank border inside the area, mm")
    ap.add_argument("--pen", type=float, default=0.5, help="pen line width, mm (sets hatch spacing)")
    ap.add_argument("--levels", type=int, default=4, help="contour levels")
    ap.add_argument("--layers", type=int, default=3, help="hatch layers (1-4)")
    ap.add_argument("--spacing", type=float, default=None, help="hatch spacing, mm (default 2x pen width)")
    ap.add_argument("--amplitude", type=float, default=None, help="fuzz/radial zigzag amplitude, mm (default 0.75*spacing; 0 = pure arcs)")
    ap.add_argument("--anchor", choices=["left", "right"], default="left", help="radial: which motor's leg stays fixed")
    ap.add_argument("--anchor-dist", type=float, default=1500.0, help="radial: distance between motors, mm (match firmware)")
    ap.add_argument("--draw-x0", type=float, default=350.0, help="radial: drawing origin X from left motor, mm (match firmware)")
    ap.add_argument("--draw-y0", type=float, default=400.0, help="radial: drawing origin Y below motors, mm (match firmware)")
    ap.add_argument("--threshold", type=float, default=None, help="centreline: darkness 0-1 that counts as ink (default: automatic)")
    ap.add_argument("--blur", type=float, default=1.5, help="gaussian blur sigma in px")
    ap.add_argument("--simplify", type=float, default=1.0, help="contour simplification, px")
    ap.add_argument("--min-len", type=float, default=2.0, help="drop paths shorter than this, mm")
    ap.add_argument("--no-contrast", action="store_true", help="skip CLAHE contrast boost")
    ap.add_argument("--invert", action="store_true", help="draw light areas (e.g. white chalk on dark)")
    ap.add_argument("--max-px", type=int, default=1200, help="working resolution")
    ap.add_argument("--speed", type=float, default=30.0, help="drawing speed, mm/s")
    ap.add_argument("--travel", type=float, default=60.0, help="pen-up speed, mm/s")
    ap.add_argument("--preview", default=None, help="write a PNG preview here")
    a = ap.parse_args()

    center = (-a.draw_x0 if a.anchor == "left" else a.anchor_dist - a.draw_x0, -a.draw_y0)
    gray = prepare_gray(load_gray(a.image, a.max_px), not a.no_contrast, a.invert)
    mm, _ = build_paths(gray, a.width, a.height, a.mode, a.margin, a.pen, a.levels,
                        a.layers, a.spacing, a.blur, a.simplify, a.min_len,
                        a.amplitude, center, threshold=a.threshold)
    draw = sum(path_length(p) for p in mm)
    travel = sum(math.dist(mm[i][-1], mm[i + 1][0]) for i in range(len(mm) - 1)) if mm else 0
    write_gcode(program_ops(mm, a.speed, a.travel), a.out, f"{a.mode} {a.width}x{a.height}mm")
    if a.preview:
        write_preview(mm, a.width, a.height, a.preview)

    est = draw / a.speed + travel / a.travel
    print(f"{len(mm)} strokes, {draw/1000:.1f} m drawn, {travel/1000:.1f} m travel, "
          f"~{est/60:.0f} min at ideal speed -> {a.out}")


if __name__ == "__main__":
    main()
