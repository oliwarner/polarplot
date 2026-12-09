"""Calibration from the web: a 9-point cycle.

The plotter goes to a 3 x 3 grid of points without re-declaring the pen in between, so every point's
step counts share one reference, and draws a small cross at each. You measure where each cross
really is (mm from the board's left and top edges) and type it in. The fit (tools/calibrate.py, the
plain point model) then finds where each belt leaves its pulley and the belt scale (steps/mm) that
best explain the step counts, and Apply sends them to the plotter (MOTORS, SCALE, PEN, SAVE).

It ends by going back to the first point: if the step counts there differ from the first visit,
steps were lost on the way and the measurements can't be trusted.

The speed test finds how fast this plotter can move without losing steps. The step counts can't
show that (they count the steps sent, not where the motors went), so it's done with ink: for each
speed it draws the top half of a short vertical line, runs hard back and forth across the board at
that speed, comes back slowly and draws the bottom half. A straight line means nothing slipped;
a jog or gap between the halves means steps were lost. You pick the fastest straight one.
"""
import asyncio
import importlib.util
import json
import math
import time
from pathlib import Path

import numpy as np

import plotmodel as pm

_spec = importlib.util.spec_from_file_location("calibrate", Path(__file__).resolve().parents[1] / "tools" / "calibrate.py")
calfit = importlib.util.module_from_spec(_spec)          # the fit lives with the command-line tool
_spec.loader.exec_module(calfit)

CROSS_MM = 4.0
SPEED = 40          # mm/s between points
TEST_SPEEDS = (40, 60, 80, 100, 120, 140)   # mm/s; only those the firmware allows (STATUS max_speed)
TEST_ROUNDS = 2     # laps of the workout (4 long legs each) per speed
TEST_TICK = 10.0    # mm: each half of a test line
TEST_GAP = 25.0     # mm between test lines
TEST_ACCEL = 300.0  # mm/s^2: the firmware planner's (server.py ACCEL_MM_S2), for the expected time


def grid(board, motors):
    """The 3 x 3 grid: wide apart (a better fit), inside the board and the safe area."""
    w, h = board["w"], board["h"]
    xs = [round(w * f) for f in (0.22, 0.5, 0.78)]
    top = max(m[1] for m in motors) + 0.1 * h
    ys = [round(top + f * 0.42 * h) for f in (0.0, 0.5, 1.0)]
    pts = [(x, y) for y in ys for x in xs]
    ok = pm.safe_array(motors, np.array([p[0] for p in pts], float), np.array([p[1] for p in pts], float))
    return [p for p, good in zip(pts, ok) if good]


def leg_time(d, v, a=TEST_ACCEL):
    """Seconds for a move of d mm that starts and ends at rest, at top speed v and acceleration a."""
    return d / v + v / a if d > v * v / a else 2 * math.sqrt(d / a)


def test_layout(pts, speeds):
    """Where the speed test draws: a row of short lines across the middle of the calibration grid,
    and a workout of long legs between its corners (both motors, both ways, big load changes)."""
    xs, ys = sorted({p[0] for p in pts}), sorted({p[1] for p in pts})
    mid = ys[len(ys) // 2]
    gap = min(TEST_GAP, (xs[-1] - xs[0]) / max(1, len(speeds) - 1))
    x0 = (xs[0] + xs[-1]) / 2 - gap * (len(speeds) - 1) / 2
    stations = [[round(x0 + i * gap, 1), round(mid, 1)] for i in range(len(speeds))]
    tl, br = min(pts, key=lambda p: p[0] + p[1]), max(pts, key=lambda p: p[0] + p[1])
    tr, bl = max(pts, key=lambda p: p[0] - p[1]), min(pts, key=lambda p: p[0] - p[1])
    return stations, [list(p) for p in (tl, br, tr, bl)]


class Calibration:
    def __init__(self, hub, path):
        self.hub, self.path = hub, Path(path)
        self.task = None
        self.stop_req = False
        try:
            self.s = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.s = {"points": []}
        if self.s.get("phase") in (None, "marking"):      # never run, or the hub restarted while it was marking
            self.s["phase"] = "idle"

    def busy(self):
        return self.task is not None and not self.task.done()

    def state(self):
        return dict(self.s, busy=self.busy(), grid=self.s.get("grid") or grid(self.hub.settings["board"], self.hub.link.motors()))

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({k: v for k, v in self.s.items() if k != "busy"}, indent=1))

    async def _changed(self):
        self._save()
        await self.hub.broadcast({"type": "calibration", "calibration": self.state()})

    # ------------------------------------------------------------ marking
    async def _cmd(self, line):
        r = await self.hub.link.command(line)
        if not r.startswith("ok"):
            raise RuntimeError(f"{line!r} -> {r}")
        return r

    async def _status(self):
        return json.loads((await self._cmd("STATUS"))[3:])

    async def _idle(self, every=0.15):
        while True:
            if self.stop_req:
                raise asyncio.CancelledError
            s = await self._status()
            if s["state"] == "idle" and not s["queue"]:
                return s
            await asyncio.sleep(every)

    async def start(self):
        if self.busy():
            raise RuntimeError("calibration is already running")
        s = await self._status()
        if not s.get("pen"):
            raise RuntimeError("the plotter doesn't know where the pen is: set the pen position first")
        pts = grid(self.hub.settings["board"], self.hub.link.motors())
        if len(pts) < 6:
            raise RuntimeError("not enough of the grid is inside the safe area")
        self.s = {"points": [{"name": f"P{i + 1}", "cmd": list(p), "steps": None, "xy": None} for i, p in enumerate(pts)],
                  "phase": "marking", "at": 0, "started": time.time(), "grid": pts, "fit": None, "drift": None,
                  "before": {k: s.get(k) for k in ("motors", "steps_per_mm", "fw")}, "speed": self.s.get("speed")}
        self.stop_req = False
        self.task = asyncio.create_task(self._run())
        await self._changed()

    async def _run(self):
        try:
            await self._cmd("LIFT UP")
            for i, p in enumerate(self.s["points"]):
                self.s["at"] = i
                await self._changed()
                x, y = p["cmd"]
                await self._cmd(f"GOTO {x:g} {y:g} {SPEED}")
                st = await self._idle()
                await asyncio.sleep(0.4)                     # let the gondola stop swinging
                p["steps"] = list(st["steps"])
                p["model"] = st.get("pen")
                h = CROSS_MM / 2
                await self._cmd("LIFT DOWN")
                for dx, dy in ((-h, 0), (CROSS_MM, 0), (-h, 0), (0, -h), (0, CROSS_MM), (0, -h)):
                    await self._cmd(f"JOG {dx:g} {dy:g} 8")
                await self._cmd("LIFT UP")
                await self._idle()
            first = self.s["points"][0]                      # back to the start: were any steps lost?
            await self._cmd(f"GOTO {first['cmd'][0]:g} {first['cmd'][1]:g} {SPEED}")
            st = await self._idle()
            self.s["drift"] = [int(st["steps"][k] - first["steps"][k]) for k in (0, 1)]
            self.s["phase"] = "measure"
        except asyncio.CancelledError:
            self.s["phase"] = "idle"
            self.s["error"] = "stopped"
        except Exception as e:  # noqa
            self.s["phase"] = "idle"
            self.s["error"] = str(e)
        finally:
            await self._changed()

    async def cancel(self):
        testing = (self.s.get("speed") or {}).get("phase") == "running"
        if self.busy():
            self.stop_req = True
            await self.hub.cmd("STOP", "LIFT UP")
            try:
                await asyncio.wait_for(self.task, 5)
            except Exception:  # noqa
                pass
        if not testing:                                      # stopping a speed test leaves the crosses be
            self.s["phase"] = "idle"
        await self._changed()

    # ------------------------------------------------------------ speed test
    async def speed_start(self):
        if self.busy():
            raise RuntimeError("calibration is already running")
        s = await self._status()
        if not s.get("pen"):
            raise RuntimeError("the plotter doesn't know where the pen is: set the pen position first")
        top = s.get("max_speed") or 100           # firmware from before max_speed: its cap was 100 mm/s
        speeds = [v for v in TEST_SPEEDS if v <= top + 0.5]
        if speeds[-1] < top - 5:
            speeds.append(int(top))
        pts = grid(self.hub.settings["board"], self.hub.link.motors())
        if len(pts) < 6:
            raise RuntimeError("not enough of the grid is inside the safe area")
        stations, corners = test_layout(pts, speeds)
        self.s["speed"] = {"phase": "running", "at": 0, "speeds": speeds, "stations": stations, "corners": corners,
                           "results": [], "started": time.time(), "max_speed": top, "picked": None}
        self.stop_req = False
        self.task = asyncio.create_task(self._speed_run())
        await self._changed()

    async def _speed_run(self):
        t = self.s["speed"]
        corners = t["corners"]
        legs = [(corners[k], corners[(k + 1) % 4]) for k in range(4)] * TEST_ROUNDS
        try:
            await self._cmd("LIFT UP")
            for i, (v, (sx, sy)) in enumerate(zip(t["speeds"], t["stations"])):
                t["at"] = i
                await self._changed()
                await self._cmd(f"GOTO {sx:g} {sy - TEST_TICK:g} {SPEED}")      # top half, drawn slowly
                await self._idle()
                await asyncio.sleep(0.4)
                await self._cmd("LIFT DOWN")
                await self._cmd(f"GOTO {sx:g} {sy:g} 8")
                await self._cmd("LIFT UP")
                await self._cmd(f"GOTO {corners[0][0]:g} {corners[0][1]:g} {SPEED}")
                await self._idle()
                timed = (await self.hub.link.command("MOTION RESET")).startswith("ok")   # older firmware: no
                t0 = time.monotonic()                                        # the workout, at full speed
                for _, (x, y) in legs:
                    await self._cmd(f"GOTO {x:g} {y:g} {v:g}")
                # asking for STATUS holds the pen up (the plotter serves it between pieces of a path),
                # so don't ask often while it's being timed
                await self._idle(1.0)
                took = time.monotonic() - t0
                expect = sum(leg_time(math.dist(a, b), v) for a, b in legs)
                where = json.loads((await self._cmd("MOTION"))[3:]) if timed else None
                await self._cmd(f"GOTO {sx:g} {sy:g} 20")                    # back slowly, bottom half
                await self._idle()
                await asyncio.sleep(0.4)
                await self._cmd("LIFT DOWN")
                await self._cmd(f"GOTO {sx:g} {sy + TEST_TICK:g} 8")
                await self._cmd("LIFT UP")
                await self._idle()
                t["results"].append({"speed": v, "expect_s": round(expect, 1), "took_s": round(took, 1),
                                     "kept_up": took <= expect * 1.1 + 1.5, "time": where})
            t["at"] = len(t["speeds"])
            t["phase"] = "done"
        except asyncio.CancelledError:
            t["phase"] = "idle"
            t["error"] = "stopped"
        except Exception as e:  # noqa
            t["phase"] = "idle"
            t["error"] = str(e)
        finally:
            await self._changed()

    async def speed_pick(self, v):
        """The fastest straight line: travel at that speed from now on (new jobs; drawing speed is
        the pens' business, but they shouldn't go faster than this either)."""
        t = self.s.get("speed")
        if not t or not t.get("results"):
            raise RuntimeError("run the speed test first")
        v = float(v)
        if v not in [r["speed"] for r in t["results"]]:
            raise RuntimeError(f"{v:g} mm/s wasn't tested")
        t["picked"] = v
        self.hub.settings.update({"feeds": {"travel": int(v * 60)}, "speed_limit": v})
        await self.hub.broadcast({"type": "settings", "settings": self.hub.settings.data})
        await self._changed()

    # ------------------------------------------------------------ measuring and fitting
    async def measured(self, name, x, y):
        for p in self.s["points"]:
            if p["name"] == name:
                p["xy"] = None if x in (None, "") or y in (None, "") else [float(x), float(y)]
        self.s["fit"] = None
        await self._changed()

    def _fit(self):
        pts = [p for p in self.s["points"] if p.get("xy") and p.get("steps")]
        if len(pts) < 5:
            raise RuntimeError("measure at least 5 crosses (all 9 is better)")
        before = self.s.get("before") or {}
        (ax, ay), (bx, by) = before.get("motors") or self.hub.link.motors()
        spm = float(before.get("steps_per_mm") or 80.0)
        start = {"ax": ax, "ay": ay, "bx": bx, "by": by, "spm": spm, "r": 0.0, "kA": 1.0, "kB": 1.0,
                 "mount": 0.0, "stretch": 0.0}
        p0 = pts[0]
        start["la0"] = math.hypot(p0["xy"][0] - ax, p0["xy"][1] - ay) - p0["steps"][0] / spm
        start["lb0"] = math.hypot(p0["xy"][0] - bx, p0["xy"][1] - by) - p0["steps"][1] / spm
        names = ["ax", "ay", "bx", "by", "la0", "lb0", "spm"]
        fixed = {k: v for k, v in start.items() if k not in names}
        x, err, r = calfit.fit(pts, start, names, fixed)
        p = calfit.model(x, names, fixed)
        A, B = (p["ax"], p["ay"]), (p["bx"], p["by"])
        misses = []
        for q in pts:
            mx, my = calfit.xy_from_lengths(A, B, p["la0"] + q["steps"][0] / p["spm"], p["lb0"] + q["steps"][1] / p["spm"])
            misses.append({"name": q["name"], "model": [round(mx, 2), round(my, 2)],
                           "miss": round(math.hypot(mx - q["xy"][0], my - q["xy"][1]), 2)})
        # how far off the plotter was before: where it thought each cross was vs where it is
        was = [math.hypot(q["model"][0] - q["xy"][0], q["model"][1] - q["xy"][1]) for q in pts if q.get("model")]
        return {"motors": [[round(p["ax"], 2), round(p["ay"], 2)], [round(p["bx"], 2), round(p["by"], 2)]],
                "steps_per_mm": round(p["spm"], 4), "la0": p["la0"], "lb0": p["lb0"],
                "err": {n: round(float(e), 3) for n, e in zip(names, err)},
                "rms": round(float(np.sqrt(np.mean(r ** 2))), 3), "misses": misses,
                "worst": max(m["miss"] for m in misses), "was_worst": round(max(was), 2) if was else None}

    async def fit(self):
        self.s["fit"] = await asyncio.get_running_loop().run_in_executor(None, self._fit)
        await self._changed()
        return self.s["fit"]

    async def apply(self):
        f = self.s.get("fit")
        if not f:
            raise RuntimeError("fit it first")
        if self.busy():
            raise RuntimeError("still marking")
        st = await self._idle()
        (ax, ay), (bx, by) = f["motors"]
        # where the pen is now, by the new geometry: from its step counts (same reference as the crosses)
        x, y = calfit.xy_from_lengths((ax, ay), (bx, by), f["la0"] + st["steps"][0] / f["steps_per_mm"],
                                      f["lb0"] + st["steps"][1] / f["steps_per_mm"])
        await self._cmd(f"MOTORS {ax:.2f} {ay:.2f} {bx:.2f} {by:.2f}")
        await self._cmd(f"SCALE {f['steps_per_mm']:.4f}")
        await self._cmd(f"PEN {x:.2f} {y:.2f}")
        await self._cmd("SAVE")
        self.s["phase"] = "applied"
        self.s["applied"] = time.time()
        await self._changed()
