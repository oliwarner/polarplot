#!/usr/bin/env python3
"""Fit the plotter's geometry from measured points.

The plotter is sent to a set of points without re-declaring the pen in between, so every point's
step counts share one reference. At each point the pen's real position is measured on the board
(mm from the board's left and top edges). This fits:

    motor A (x, y), motor B (x, y)    where each belt leaves its pulley, board mm
    steps_per_mm                      belt scale
    la0, lb0                          the belt lengths at steps (0, 0)

and optionally a pulley radius (the belt leaves the pulley at a tangent, so its exit point moves
around the pulley as the angle changes, and some belt wraps on or off).

Input: a JSON file, a list of {"steps": [sa, sb], "xy": [x, y]} (xy as measured). Prints the fit,
the residual at each point, and the commands that apply it.

    python3 tools/calibrate.py points.json [--radius 6.37 | --fit-radius] [--per-motor-scale]
"""
import argparse
import json
import math

import numpy as np


def belt_len(c, p, r, mirror=False):
    """Belt from the pulley centred at c to the point p, up to a constant. r = 0 is the plain point
    model. Otherwise the belt leaves the pulley at a tangent, and as its angle phi (from straight
    down, + leaning toward the board's middle) changes, belt wraps on or off the pulley: r * phi.
    The sign of r says which way: + when the belt comes off the pulley's underside (more wraps on
    as the pen moves toward the middle), - when it comes over the top."""
    dx, dy = p[0] - c[0], p[1] - c[1]
    d = math.hypot(dx, dy)
    if r == 0:
        return d
    phi = math.atan2(-dx if mirror else dx, dy)
    return math.sqrt(max(d * d - r * r, 0.0)) + r * phi


def model(params, names, fixed):
    p = dict(fixed)
    p.update(zip(names, params))
    return p


def residuals(params, names, fixed, pts):
    p = model(params, names, fixed)
    A, B, r = (p["ax"], p["ay"]), (p["bx"], p["by"]), p["r"]
    sA = p["spm"] * p.get("kA", 1.0)
    sB = p["spm"] * p.get("kB", 1.0)
    out = []
    for q in pts:
        ta, tb = tensions(A, B, q["xy"])
        la, lb = belt_len(A, q["xy"], r), belt_len(B, q["xy"], r, True)
        # a belt under tension T (in gondola weights) is longer than its wound-out length by
        # T * (mount: fixed give per weight) + T * length * (stretch per weight per mm)
        la_rest = la - ta * (p.get("mount", 0.0) + p.get("stretch", 0.0) * la)
        lb_rest = lb - tb * (p.get("mount", 0.0) + p.get("stretch", 0.0) * lb)
        out.append(la_rest - (p["la0"] + q["steps"][0] / sA))
        out.append(lb_rest - (p["lb0"] + q["steps"][1] / sB))
    return np.array(out)


def tensions(A, B, xy):
    """Belt tensions in units of the gondola's weight (firmware World.tensions)."""
    x, y = xy
    la, lb = math.hypot(x - A[0], y - A[1]), math.hypot(x - B[0], y - B[1])
    uax, uay = (A[0] - x) / la, (A[1] - y) / la
    ubx, uby = (B[0] - x) / lb, (B[1] - y) / lb
    det = uax * uby - ubx * uay
    return ubx / det, -uax / det


def fit(pts, start, names, fixed, iters=200):
    """Levenberg-Marquardt on the belt-length residuals (numerical Jacobian)."""
    x = np.array([start[n] for n in names], float)

    def jac(x, r0):
        J = np.empty((len(r0), len(x)))
        for j in range(len(x)):
            h = 1e-6 * max(1.0, abs(x[j]))
            xh = x.copy()
            xh[j] += h
            J[:, j] = (residuals(xh, names, fixed, pts) - r0) / h
        return J

    r0 = residuals(x, names, fixed, pts)
    lam = 1e-3
    for _ in range(iters):
        J = jac(x, r0)
        g, H = J.T @ r0, J.T @ J
        dx = np.linalg.solve(H + lam * np.diag(np.diag(H) + 1e-9), -g)
        r1 = residuals(x + dx, names, fixed, pts)
        if r1 @ r1 < r0 @ r0:
            x, r0, lam = x + dx, r1, lam / 3
            if np.max(np.abs(dx)) < 1e-9:
                break
        else:
            lam *= 4
            if lam > 1e9:
                break
    J = jac(x, r0)
    dof = max(1, len(r0) - len(x))
    s2 = float(r0 @ r0) / dof
    try:
        err = np.sqrt(np.abs(np.diag(np.linalg.inv(J.T @ J)))) * np.sqrt(s2)
    except np.linalg.LinAlgError:
        err = np.full(len(x), float("nan"))
    return x, err, r0


def xy_from_lengths(A, B, la, lb):
    """The firmware's forward model (point pulleys): where the pen is for two belt lengths."""
    ax, ay = A
    d = math.hypot(B[0] - ax, B[1] - ay)
    ux, uy = (B[0] - ax) / d, (B[1] - ay) / d
    t = (la * la - lb * lb + d * d) / (2 * d)
    h = math.sqrt(max(la * la - t * t, 0.0))
    return ax + t * ux - h * uy, ay + t * uy + h * ux


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("points")
    ap.add_argument("--motors", default="21.5,32,578.5,32", help="starting guess ax,ay,bx,by")
    ap.add_argument("--spm", type=float, default=80.0, help="starting steps/mm")
    ap.add_argument("--radius", type=float, default=0.0, help="pulley radius to model (mm); 0 = point model")
    ap.add_argument("--fit-radius", action="store_true")
    ap.add_argument("--fix-spm", action="store_true", help="hold steps/mm at --spm")
    ap.add_argument("--per-motor-scale", action="store_true")
    ap.add_argument("--fit-mount", action="store_true", help="fit belt-length give per unit tension (mount flex)")
    ap.add_argument("--fit-stretch", action="store_true", help="fit belt stretch per unit tension per mm")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    pts = json.load(open(a.points))
    ax, ay, bx, by = [float(v) for v in a.motors.split(",")]
    start = {"ax": ax, "ay": ay, "bx": bx, "by": by, "spm": a.spm, "r": a.radius, "kA": 1.0, "kB": 1.0,
             "mount": 0.0, "stretch": 0.0}
    # starting belt lengths: from the first point and the guessed geometry
    p0 = pts[0]
    start["la0"] = belt_len((ax, ay), p0["xy"], a.radius) - p0["steps"][0] / a.spm
    start["lb0"] = belt_len((bx, by), p0["xy"], a.radius, True) - p0["steps"][1] / a.spm
    names = ["ax", "ay", "bx", "by", "la0", "lb0"]
    if not a.fix_spm:
        names.append("spm")
    if a.fit_radius:
        names.append("r")
    if a.per_motor_scale:
        names.append("kB")
    if a.fit_mount:
        names.append("mount")
    if a.fit_stretch:
        names.append("stretch")
    fixed = {k: v for k, v in start.items() if k not in names}
    if 2 * len(pts) < len(names) + 3:
        raise SystemExit(f"{len(pts)} measured points can't pin down {len(names)} parameters: "
                         f"measure at least {(len(names) + 4) // 2}")
    x, err, r = fit(pts, start, names, fixed)
    p = model(x, names, fixed)
    rms = float(np.sqrt(np.mean(r ** 2)))
    if a.json:
        print(json.dumps({"params": p, "err": dict(zip(names, err.tolist())), "rms": rms}))
        return
    print(f"{len(pts)} points, {len(names)} parameters, belt-length RMS residual {rms:.2f} mm")
    for n, v, e in zip(names, x, err):
        print(f"  {n:4} = {v:9.3f}  +- {e:.3f}")
    A, B = (p["ax"], p["ay"]), (p["bx"], p["by"])
    print("  point          measured          model says      miss (mm)")
    for q in pts:
        if p["r"] != 0 or p.get("mount") or p.get("stretch"):
            mx, my = float("nan"), float("nan")
        else:
            mx, my = xy_from_lengths(A, B, p["la0"] + q["steps"][0] / (p["spm"] * p.get("kA", 1)),
                                     p["lb0"] + q["steps"][1] / (p["spm"] * p.get("kB", 1)))
        print(f"  {str(q.get('name', '')):8} ({q['xy'][0]:6.1f}, {q['xy'][1]:6.1f})  ({mx:6.1f}, {my:6.1f})"
              f"   {math.hypot(mx - q['xy'][0], my - q['xy'][1]):5.2f}")
    print(f"\nApply: MOTORS {p['ax']:.2f} {p['ay']:.2f} {p['bx']:.2f} {p['by']:.2f} ; SCALE {p['spm']:.4f} ;"
          " then PEN <where the pen really is> ; SAVE")


if __name__ == "__main__":
    main()
