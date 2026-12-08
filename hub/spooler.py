"""Spooler: streams one job at a time to the plotter.

The firmware queues up to 40 lines and answers "ok" when it has QUEUED a line (holding the reply
while its queue is full), so the spooler just keeps a few lines in flight. Real progress comes from
the firmware's `completed` counter. Before a job starts (or resumes from line N) the hub sets the
drawing origin with PAPER, lifts the pen and travels to the start point.

Multi-pen jobs: an `M6 T<n>` line means "change to pen n". The spooler lets everything before it
finish, parks the gondola in its cradle (if there is one; otherwise the pen just stays lifted), says
which pen it wants (web pages and the push URL) and waits for "pen changed". The firmware gets an
M5 in the M6's place, so its line count still matches the program. The pen that's in when a job
starts or resumes is the one in use at that line (Start asks you to check).

Pens whose holders need more clearance lift higher: each pen's preset has a `lift` (servo us past
the up position), sent as LIFTEXTRA when the job starts and when the pen is changed (the new pen
goes in at its own height). The firmware keeps it until the next one, so manual moves afterwards
use the last pen's lift too.
"""
import asyncio
import json
import logging
import time

from . import geometry
from .config import pen_presets
from .gcode import job_pens, normalise, pen_label

log = logging.getLogger("hub.spooler")
WINDOW = 8


class StartRefused(Exception):
    pass


class Spooler:
    def __init__(self, link, store, settings, notify, pen_ok):
        self.link, self.store, self.settings, self.notify = link, store, settings, notify
        self.pen_ok = pen_ok                # callable: has someone confirmed the pen position since a reboot?
        self.job = None
        self.task = None
        self.stop_req = False
        self.base = None            # plotter `completed` count when our lines began
        self.from_line = 0
        self.total = 0
        self.phase = "idle"         # idle | starting | printing | paused | pen_change | stopping
        self._last_save = 0.0
        self.pens = []
        self.pen = 0                # the pen in the plotter now (index into the job's pens)
        self.pen_wait = None        # {"pen": n, "line": i, "since": t} while waiting for a pen change
        self._pen_ok = asyncio.Event()
        self.on_event = None        # async (kind, title, text, data): notifications

    def busy(self):
        return self.task is not None and not self.task.done()

    def info(self):
        if not self.job:
            return {"phase": "idle"}
        p = self.job["progress"]
        return {"phase": self.phase, "job_id": self.job["id"], "name": self.job["name"],
                "lines_done": p["lines_done"], "lines": self.total, "started": p.get("started"),
                "pen": self.pen, "pens": len(self.pens), "pen_wait": self.pen_wait}

    # ------------------------------------------------------------- start
    async def start(self, job, program, from_line=0):
        if self.busy():
            raise StartRefused("a job is already printing")
        if not self.link.connected:
            raise StartRefused("the plotter is not connected")
        for _ in range(30):                              # give a just-finished move up to 3 s to settle
            r = await self.link.command("STATUS")        # fresh: the polled copy can be 250 ms old
            if not r.startswith("ok "):
                raise StartRefused(f"the plotter answered {r!r}")
            st = json.loads(r[3:])
            if st.get("state") == "idle" and not st.get("queue"):
                break
            await asyncio.sleep(0.1)
        else:
            raise StartRefused("the plotter is busy")
        if not st.get("pen"):
            raise StartRefused("the plotter doesn't know where the pen is: set the pen position first")
        if not self.pen_ok():
            raise StartRefused("the plotter restarted, so its pen position may be wrong: "
                               "set it, or confirm it, on the Control tab first")
        probs = geometry.problems(self.settings, self.link.motors(), job["paper"], job["offset"], program)
        if probs:
            raise StartRefused("can't draw it here: " + "; ".join(probs))
        if not 0 <= from_line < len(program.lines):
            raise StartRefused("nothing left to draw")
        self.job, self.stop_req, self.from_line = job, False, from_line
        self.total, self.base, self.phase = len(program.lines), None, "starting"
        self.pens, self.pen, self.pen_wait = job_pens(job, program), program.pen_at(from_line), None
        job["state"] = "printing"
        job["progress"].update(lines_done=from_line, from_line=from_line, started=time.time(), finished=None,
                               waited=0.0)
        self.store.add_log(job, "started" if from_line == 0 else f"resumed from line {from_line + 1}")
        self.store.save(job)
        self.task = asyncio.create_task(self._run(job, program, from_line))
        await self.notify("jobs")

    async def _ask_ok(self, conn, line):
        for _ in range(12):
            r = await conn.ask(line, timeout=120)
            if "cancelled by STOP" not in r:         # the firmware refuses G-code for 2 s after a STOP
                break
            await asyncio.sleep(0.25)
        if not r.startswith("ok"):
            raise RuntimeError(f"{line!r} -> {r}")
        return r

    async def _status(self, conn):
        return json.loads((await self._ask_ok(conn, "STATUS"))[3:])

    async def _wait_idle(self, conn, timeout=300):
        t_end = time.time() + timeout
        while time.time() < t_end:
            s = await self._status(conn)
            if s["state"] == "idle" and not s["queue"]:
                return s
            await asyncio.sleep(0.1)
        raise RuntimeError("the plotter did not become idle")

    async def _run(self, job, program, from_line):
        conn = None
        lines = program.lines[from_line:]
        try:
            conn = await self.link.open_stream()
            ox, oy = geometry.origin(job["paper"], job["offset"])
            # a box canvas: the surface stands off the board, so every point is moved to where the
            # firmware's flat belt maths puts the pen in the right place on it
            dz = float(job["paper"].get("thickness") or 0.0)
            if dz:
                motors = self.link.motors()
                lines = [geometry.lift_line(ln, ox, oy, motors, dz) for ln in lines]
            sx, sy, pen = program.state_before(from_line)
            start = geometry.lift_line(f"G0 X{sx:.2f} Y{sy:.2f}", ox, oy, self.link.motors(), dz)
            await self._set_lift(conn, self.pen)         # before the M5 below, which lifts to it
            pre = [f"PAPER {ox:.2f} {oy:.2f}", "G21", "G90", "M5", start]
            if pen:
                pre.append("M3")
            for line in pre:
                await self._ask_ok(conn, line)
            self.base = (await self._wait_idle(conn))["completed"]
            self.phase = "printing"
            await self.notify("jobs")
            sent = got = 0
            while got < len(lines) and not self.stop_req:
                while sent < len(lines) and sent - got < WINDOW and not self.stop_req and not lines[sent].startswith("M6"):
                    await conn.send(lines[sent])
                    sent += 1
                if got == sent and sent < len(lines) and lines[sent].startswith("M6"):
                    await self._pen_change(conn, job, int(lines[sent].split("T")[1]), from_line + sent)
                    sent += 1
                    got += 1
                    continue
                if got == sent:
                    break                                # stopped
                r = await conn.recv(timeout=300)
                if self.stop_req:
                    break
                if not r.startswith("ok"):
                    raise RuntimeError(f"line {from_line + got + 1} ({lines[got]!r}): {r}")
                got += 1
            if self.stop_req:
                return                                   # stop() has already flushed the plotter
            while True:                                  # all queued: wait for the pen to finish
                s = await self._status(conn)
                self.on_status(s)
                if s.get("error"):
                    raise RuntimeError("plotter error: " + s["error"])
                if s["completed"] - self.base >= len(lines) and s["state"] == "idle":
                    break
                await asyncio.sleep(0.25)
            await self._finish(job, "done", "finished")
            await self._event("job_end", f"Finished: {job['name']}", "The drawing is done. Time to take the paper down.")
            c = self.settings["cradle"]
            if c.get("enabled") and c.get("auto_park") and s.get("cradle"):
                try:
                    await self._ask_ok(conn, f"PARK {float(c.get('slack', 5.0)):g}")
                except Exception as e:  # noqa
                    log.warning("couldn't park after the job: %s", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa
            log.warning("job %s interrupted: %s", job["id"], e)
            await self._finish(job, "interrupted", f"interrupted: {e}")
            if not self.stop_req:
                await self._event("job_problem", f"Interrupted: {job['name']}",
                                  f"It stopped at line {job['progress']['lines_done']}: {e}. It can be resumed from the Jobs tab.")
        finally:
            if conn:
                await conn.close()

    async def _event(self, kind, title, text, data=None):
        if self.on_event:
            try:
                await self.on_event(kind, title, text, data)
            except Exception as e:  # noqa
                log.warning("notification failed: %s", e)

    async def _pen_change(self, conn, job, pen, line):
        """Line `line` is M6 T<pen>: finish what's queued, park, ask for the pen, wait."""
        await self._ask_ok(conn, "M5")                   # stands in for the M6 (keeps the line count)
        if pen == self.pen:
            return                                       # that pen is already in
        s = await self._wait_idle(conn, timeout=3600)
        self.on_status(s)
        c = self.settings["cradle"]
        parked = False
        if c.get("enabled") and c.get("pen_change", True) and s.get("cradle"):
            try:
                await self._ask_ok(conn, f"PARK {float(c.get('slack', 5.0)):g}")
                parked = True
            except Exception as e:  # noqa
                log.warning("couldn't park for the pen change: %s", e)
        await self._set_lift(conn, pen)                  # the new pen goes in at its own height
        self._pen_ok.clear()
        self.pen_wait = {"pen": pen, "from": self.pen, "line": line, "since": time.time(), "parked": parked}
        self.phase = "pen_change"
        want = pen_label(self.pens, pen)
        self.store.add_log(job, f"waiting for {want}")
        self.store.save(job)
        await self.notify("jobs")
        where = "It's resting in the cradle." if parked else "The pen is lifted where it stopped."
        await self._event("pen_change", f"Pen change: {want}",
                          f"{job['name']} needs {want} next. {where} Change the pen, then press Pen changed.",
                          {"pen": pen, "color": self.pens[pen]["color"] if pen < len(self.pens) else None})
        while not self._pen_ok.is_set() and not self.stop_req:
            try:
                await asyncio.wait_for(self._pen_ok.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
        job["progress"]["waited"] = job["progress"].get("waited", 0.0) + time.time() - self.pen_wait["since"]
        self.pen_wait = None
        if self.stop_req:
            return
        self.pen = pen
        self.phase = "printing"
        self.store.add_log(job, f"{pen_label(self.pens, pen)} in: carrying on")
        self.store.save(job)
        await self.notify("jobs")

    def pen_lift(self, i):
        """Pen i's extra lift (servo us), from its preset as it is now."""
        pen = self.pens[i] if 0 <= i < len(self.pens) else {}
        pr = pen_presets(self.settings).get(pen.get("type") or "") or {}
        try:
            return max(0.0, float(pr.get("lift") or 0))
        except (TypeError, ValueError):
            return 0.0

    async def _set_lift(self, conn, i):
        lift = self.pen_lift(i)
        r = await conn.ask(f"LIFTEXTRA {lift:g}", timeout=30)
        if not r.startswith("ok"):                       # older firmware: carry on at the usual height
            if lift:
                log.warning("couldn't set the pen lift (%s): update the firmware", r)
                self.store.add_log(self.job, f"pen lift not set ({r}): the plotter's firmware needs updating")

    async def pen_changed(self):
        if self.phase != "pen_change":
            raise StartRefused("nothing is waiting for a pen change")
        self._pen_ok.set()

    async def _finish(self, job, state, note):
        if job["state"] in ("printing", "paused"):
            job["state"] = state
        if state == "done":
            job["progress"]["lines_done"] = self.total
        job["progress"]["finished"] = time.time()
        self.store.add_log(job, note)
        self.store.save(job)
        self.phase = "idle"
        self.job = None
        await self.notify("jobs")

    # ------------------------------------------------------------- live updates
    def on_status(self, st):
        """Called on every plotter STATUS: turn the firmware's counter into job progress."""
        job = self.job
        if not job or self.base is None or not st:
            return
        done = self.from_line + max(0, min(self.total - self.from_line, st.get("completed", 0) - self.base))
        if done != job["progress"]["lines_done"]:
            job["progress"]["lines_done"] = done
            if time.time() - self._last_save > 1.0:     # what a resume after a power cut starts from
                self._last_save = time.time()
                self.store.save(job)

    # ------------------------------------------------------------- control
    async def pause(self):
        if not self.busy():
            raise StartRefused("nothing is printing")
        if self.phase == "pen_change":
            raise StartRefused("it's already waiting, for a pen change")
        await self.link.command("PAUSE")
        self.phase = "paused"
        self.job["state"] = "paused"
        self.store.save(self.job)
        await self.notify("jobs")

    async def resume(self):
        if not self.busy():
            raise StartRefused("nothing is printing")
        if self.phase == "pen_change":
            return await self.pen_changed()
        await self.link.command("RESUME")
        self.phase = "printing"
        self.job["state"] = "printing"
        self.store.save(self.job)
        await self.notify("jobs")

    async def stop(self):
        """Halt now: flush the plotter's queue, lift the pen. The job can be resumed later."""
        job = self.job
        self.stop_req = True
        self._pen_ok.set()
        self.phase = "stopping"
        try:
            await self.link.command("STOP")
            await self.link.command("LIFT UP")
        finally:
            if self.task:
                try:
                    await asyncio.wait_for(self.task, 10)
                except (asyncio.TimeoutError, Exception):  # noqa
                    self.task.cancel()
            if job:
                if self.link.status:
                    self.on_status(self.link.status)
                job["state"] = "stopped"
                await self._finish(job, "stopped", f"stopped at line {job['progress']['lines_done']}")


def load_program(store, job):
    return normalise(store.program_text(job))
