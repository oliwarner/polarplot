#!/usr/bin/env python3
"""Calibration session helper: drive the plotter (through the hub) to points, draw a small cross at
each, record the exact step counts, then take the measured positions and fit the geometry.

    calsession.py home X Y            the pen is really at board X, Y (measured): declare it, mark it
    calsession.py start               new session from wherever the pen is now (no re-declaring)
    calsession.py go NAME X Y         go to board X, Y (as the plotter believes) and record it, no drawing
    calsession.py mark NAME X Y       go to board X, Y (as the plotter believes), draw a cross, record it
    calsession.py grid                mark the standard grid
    calsession.py measured NAME X Y   record where the cross NAME really is (board mm, measured)
    calsession.py show                list the points
    calsession.py fit [calibrate.py options]
    calsession.py servo US [MS]       ease the pen servo to a pulse width (for finding up/down)

Points live in ~/.local/share/polarplot/calibration/session.json (POLARPLOT_CAL to change).
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HUB = os.environ.get("POLARPLOT_HUB", "http://localhost:8080")
FILE = Path(os.environ.get("POLARPLOT_CAL", Path.home() / ".local/share/polarplot/calibration/session.json"))
CROSS_MM = 4.0
GRID = [(x, y) for y in (130, 260, 390, 550) for x in (130, 300, 470)]


def cmd(line, ok=True):
    req = urllib.request.Request(HUB + "/api/plotter/command", data=json.dumps({"line": line}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        reply = json.loads(r.read())["reply"]
    if ok and not reply.startswith("ok"):
        raise SystemExit(f"{line!r} -> {reply}")
    return reply


def status():
    return json.loads(cmd("STATUS")[3:])


def wait_idle():
    while True:
        s = status()
        if s["state"] == "idle" and not s["queue"]:
            return s
        time.sleep(0.15)


def load():
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {"points": []}


def save(d):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(d, indent=1))


def cross():
    h = CROSS_MM / 2
    cmd("LIFT DOWN")
    for dx, dy in ((-h, 0), (CROSS_MM, 0), (-h, 0), (0, -h), (0, CROSS_MM), (0, -h)):
        cmd(f"JOG {dx:g} {dy:g} 8")
    cmd("LIFT UP")
    return wait_idle()


def mark(d, name, x, y):
    cmd("LIFT UP")
    cmd(f"GOTO {x:g} {y:g} 40")
    s = wait_idle()
    time.sleep(0.4)                                  # let the gondola stop swinging
    steps = list(s["steps"])
    after = cross()
    if list(after["steps"]) != steps:
        print(f"  note: steps after the cross {after['steps']} != {steps}")
    d["points"] = [p for p in d["points"] if p["name"] != name]
    d["points"].append({"name": name, "steps": steps, "cmd": [x, y], "model": s["pen"], "xy": None,
                        "t": time.time()})
    save(d)
    print(f"{name}: at {s['pen']} (plotter's belief), steps {steps}")


def main():
    a = sys.argv[1:]
    if not a:
        raise SystemExit(__doc__)
    d = load()
    op = a[0]
    if op == "home":
        x, y = float(a[1]), float(a[2])
        wait_idle()
        cmd("LIFT UP")
        cmd(f"PEN {x:g} {y:g}")
        d = {"points": [], "started": time.time(), "home": [x, y],
             "plotter": {k: status()[k] for k in ("motors", "steps_per_mm", "fw")}}
        save(d)
        s = cross()
        d["points"].append({"name": "home", "steps": s["steps"], "cmd": [x, y], "model": s["pen"], "xy": [x, y]})
        save(d)
        print(f"declared the pen at ({x:g}, {y:g}) and drew a cross there; steps {s['steps']}")
    elif op == "start":
        s = wait_idle()
        d = {"points": [], "started": time.time(),
             "plotter": {k: s[k] for k in ("motors", "steps_per_mm", "fw")}}
        d["points"].append({"name": "p0", "steps": s["steps"], "cmd": s["pen"], "model": s["pen"], "xy": None})
        save(d)
        print(f"new session; the plotter believes the pen is at {s['pen']}, steps {s['steps']}")
    elif op == "go":
        name, x, y = a[1], float(a[2]), float(a[3])          # leaves the pen up or down as it is
        cmd(f"GOTO {x:g} {y:g} {os.environ.get('CAL_SPEED', '40')}")
        s = wait_idle()
        d["points"] = [p for p in d["points"] if p["name"] != name]
        d["points"].append({"name": name, "steps": s["steps"], "cmd": [x, y], "model": s["pen"], "xy": None,
                            "t": time.time()})
        save(d)
        print(f"{name}: at {s['pen']} (plotter's belief), steps {s['steps']}")
    elif op == "mark":
        mark(d, a[1], float(a[2]), float(a[3]))
    elif op == "grid":
        for i, (x, y) in enumerate(GRID, 1):
            mark(d, f"g{i}", x, y)
        home = d.get("home")
        if home:
            cmd("LIFT UP")
            cmd(f"GOTO {home[0]:g} {home[1]:g} 40")
            s = wait_idle()
            print(f"back at home: steps {s['steps']} (were [0, 0] there; a difference means lost steps)")
    elif op == "measured":
        for p in d["points"]:
            if p["name"] == a[1]:
                p["xy"] = [float(a[2]), float(a[3])]
                save(d)
                break
        else:
            raise SystemExit(f"no point {a[1]}")
    elif op == "show":
        for p in d["points"]:
            print(f"{p['name']:6} cmd {p['cmd']}  plotter thinks {p['model']}  measured {p['xy']}  steps {p['steps']}")
    elif op == "fit":
        pts = [p for p in d["points"] if p.get("xy")]
        tmp = FILE.with_suffix(".fit.json")
        tmp.write_text(json.dumps(pts))
        pl = d.get("plotter", {})
        m = pl.get("motors") or [[21.5, 32], [578.5, 32]]
        extra = ["--motors", f"{m[0][0]},{m[0][1]},{m[1][0]},{m[1][1]}", "--spm", str(pl.get("steps_per_mm", 80))]
        venv = Path(__file__).resolve().parents[1] / ".venv/bin/python"     # calibrate.py needs numpy
        py = str(venv) if venv.exists() else sys.executable
        subprocess.run([py, str(Path(__file__).with_name("calibrate.py")), str(tmp)] + extra + a[1:])
    elif op == "servo":
        print(cmd(f"SERVOTEST {a[1]}" + (f" {a[2]}" if len(a) > 2 else "")))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
