"""The hub's HTTP/WebSocket API and the web client."""
import asyncio
import concurrent.futures
import hashlib
import json
import logging
import re
import tempfile
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

import cv2
import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import documents, drawing, firmware, geometry, pipeline, testcard
from .autosave import Autosaves
from .notify import Notifier
from .calibration import Calibration
from .config import (DATA_DIR, DEFAULT_MEDIA, MEDIA, MIN_SPEED, PAPERS, PEN_FIELDS, PEN_TYPES, Settings, migrate_settings,
                     migrate_speeds, pen_presets)
from .gcode import clip_text, default_pens, job_pens, normalise
from .jobs import RESUMABLE, JobStore
from .plotter import NotConnected, PlotterLink
from .printer import PrinterService
from .spooler import Spooler, StartRefused, load_program

log = logging.getLogger("hub")
STATIC = Path(__file__).parent / "static"


class Hub:
    def __init__(self):
        self.settings = Settings()
        self.data = DATA_DIR
        (self.data / "images").mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.data)
        self.autosaves = Autosaves(self.data, self.store)
        self.clients = set()
        self.link = PlotterLink(self.settings, self._on_link)
        self._last_accepted = None
        self.expect_reboot = False             # set while the hub restarts the plotter itself (firmware update)
        # The last pen position the hub saw while it was trusted. The plotter keeps its live position
        # only in RAM (its flash is cheap: it's written only for settings and parking), so after a
        # reset the hub puts this back. In memory from every STATUS; saved in state.json when the
        # plotter stops, so it outlives a hub restart too.
        self.last_pen = None
        self.state_file = self.data / "state.json"
        try:
            self.state = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.announce = None                   # the plotter's last "I'm here" broadcast
        self.updater = firmware.Updater(self)
        # the firmware-update key: made on first run in firmware/fw_key.py (an older hub kept it in settings)
        old_key = self.settings.data["firmware"].pop("key", None)
        firmware.ensure_key(self.settings["firmware"]["dir"], old_key)
        if old_key is not None:
            self.settings.save()
        self._fw_local = (None, 0.0)
        self.spooler = Spooler(self.link, self.store, self.settings, self.broadcast_kind, lambda: self.pen_ok)
        self.cal = Calibration(self, self.data / "calibration" / "web-session.json")
        for job in self.store.jobs.values():   # jobs from before paper was per-job
            if "paper" not in job:
                job["paper"] = dict(self.settings["paper"])
                self.store.save(job)
        self.pool = concurrent.futures.ProcessPoolExecutor(max_workers=2)
        self.previews = OrderedDict()          # preview id -> dict(program, params, image_id, size)
        self.programs = OrderedDict()          # job id -> Program (parsed program.gcode)
        self.last_status_msg = None
        self.printer = PrinterService(self)
        self.notifier = Notifier(self)
        self.spooler.on_event = self.notifier.send

    # ---------------------------------------------------------------- live
    def status_msg(self):
        return {"type": "status", "connected": self.link.connected, "error": self.link.error,
                "plotter": self.link.status, "spool": self.spooler.info(), "motors": self.link.motors(),
                "pen_ok": self.pen_ok, "pen_lost": None if self.pen_ok else self.pen_lost, "firmware": self.firmware_info(), "printer": self.printer.info(),
                "address": "%s:%s" % self.link.addr}

    async def _on_link(self, link):
        st = link.status if link.connected else None
        if st is not None:
            acc = st.get("accepted", 0)
            if st.get("boot"):
                await self.seen_boot(st["boot"], st.get("started"))
            elif self._last_accepted is not None and acc < self._last_accepted:
                await self.rebooted()           # older firmware without a boot number: counters went to 0
            self._last_accepted = acc
            self.remember_pen(st)
            if not self.pen_ok and st.get("parked"):
                self.pen_ok = True              # it sat in its cradle: the saved position is right
                await self.log("the pen is in its cradle, so its position is known")
        self.spooler.on_status(link.status)
        await self.broadcast(self.status_msg())

    def remember_pen(self, st):
        """Keep the plotter's position while it can be trusted (not after a restart until it's checked,
        and not while parked: the plotter keeps that itself)."""
        pen = st.get("pen")
        if not pen or not self.pen_ok or st.get("parked") or st.get("boot") != self.state.get("last_boot"):
            return
        self.last_pen = pen
        if st.get("state") == "idle" and not st.get("queue") and self.state.get("last_pen") != pen:
            self.state["last_pen"] = pen
            self.state_file.write_text(json.dumps(self.state))

    async def restore_pen(self, pen):
        """After a reset: tell the plotter where the pen last was. It stays in doubt until checked."""
        for _ in range(20):                        # the command connection may still be coming up
            try:
                r = await self.link.command(f"PEN {pen[0]:g} {pen[1]:g}")
                if r.startswith("ok"):
                    await self.log(f"put back the last pen position the hub saw, {pen[0]:g}, {pen[1]:g}: check it before plotting")
                    return
            except NotConnected:
                pass
            await asyncio.sleep(1)
        await self.log("couldn't put back the last pen position: set it by hand")

    async def seen_boot(self, n, started=None):
        last = self.state.get("last_boot")
        if last != n:
            self.state["last_boot"] = n
            # keep a short history of restarts and why the chip says it started (STATUS "started")
            why = (started or {}).get("why") or "unknown (older firmware)"
            self.state["restarts"] = (self.state.get("restarts") or [])[-29:] + [
                {"t": time.time(), "boot": n, "why": why, "fw": (self.link.status or {}).get("fw")}]
            self.state_file.write_text(json.dumps(self.state))
            if last is not None:
                log.warning("the plotter restarted (boot %s): %s", n, why)
                await self.rebooted(why)

    # Whether the pen position can be trusted: False after the plotter restarted or its motors were let go,
    # until someone checks the pen. Kept in state.json, so a hub restart doesn't forget the doubt.
    @property
    def pen_ok(self):
        return not self.state.get("pen_lost")

    @pen_ok.setter
    def pen_ok(self, ok):
        if ok == self.pen_ok:
            return
        if ok:
            self.state.pop("pen_lost", None)
        else:
            self.state["pen_lost"] = "restart"
        self.state_file.write_text(json.dumps(self.state))

    @property
    def pen_lost(self):
        """Why the position is in doubt: "restart" or "release" (the motors were let go), or None."""
        return self.state.get("pen_lost")

    @pen_lost.setter
    def pen_lost(self, why):
        self.state["pen_lost"] = why
        self.state_file.write_text(json.dumps(self.state))

    async def released(self):
        """The motors were let go: the gondola can drop or slide, so its position is in doubt, just as after
        a power cut (Recover). Not if it's parked in its cradle, which holds it."""
        if (self.link.status or {}).get("parked"):
            return
        self.pen_ok = False
        self.pen_lost = "release"
        await self.log("the motors were released: check the pen position before plotting")
        await self.broadcast(self.status_msg())

    async def rebooted(self, why=None):
        """The plotter restarted (power cut, reset...). Its flash only has the position from when it was
        last parked, homed or set up, so the hub puts back the last position it saw. That's still wrong
        if the gondola dropped or the pen was moving, so ask for a check - unless the hub restarted it
        on purpose (firmware update; the plotter saves first), or it was parked."""
        if self.expect_reboot or self.updater.busy():
            await self.log("the plotter restarted for its firmware update")
            return
        if why:
            await self.log(f"the plotter restarted: {why}")
        if (self.link.status or {}).get("parked"):
            await self.log("the plotter restarted with the pen in its cradle: position kept")
            return
        self.pen_ok = False
        self.pen_lost = "restart"
        pen = self.last_pen or self.state.get("last_pen")
        if pen:
            asyncio.create_task(self.restore_pen(pen))
        log.warning("the plotter restarted: pen position needs checking")
        await self.broadcast({"type": "log", "t": time.time(),
                              "text": "The plotter restarted. Check the pen position before plotting."})

    async def on_announce(self, msg, src):
        """A boot announcement: learn the plotter's address (it may have changed) and its boot number."""
        ip = msg.get("ip") or src
        if ip.startswith("127."):                 # a test-mode firmware on this machine
            if not self.settings["plotter"]["host"].startswith("127."):
                return                            # ...never let it steal a hub that's pointed at a real plotter
            ip = "127.0.0.1"
        self.announce = {"ip": ip, "port": msg.get("port", 2323), "boot": msg.get("boot"), "fw": msg.get("fw"),
                         "seen": time.time()}
        p = self.settings["plotter"]
        if self.settings["follow_announce"] and (ip, int(self.announce["port"])) != (p["host"], int(p["port"])):
            await self.log(f"the plotter announced itself at {ip}: switching to it")
            self.settings.update({"plotter": {"host": ip, "port": int(self.announce["port"])}})
            self.link.reconnect()
            await self.broadcast({"type": "settings", "settings": self.settings.data})
        if msg.get("boot"):
            await self.seen_boot(msg["boot"], msg.get("started"))

    def firmware_info(self):
        st = self.link.status or {}
        fw_dir = self.settings["firmware"]["dir"]
        stamp = max((Path(fw_dir) / f).stat().st_mtime for f in firmware.FILES if (Path(fw_dir) / f).exists()) \
            if Path(fw_dir).exists() else 0
        mpy = self.settings["firmware"].get("precompile", True) and bool(st.get("mpy"))
        if self._fw_local[1] != (stamp, mpy):          # (worked out again only when the files or the plotter change)
            key = (stamp, mpy)
            self._fw_local = (firmware.local_version(fw_dir, mpy and firmware.can_precompile(st)), key)
        return {"plotter": st.get("fw"), "local": self._fw_local[0], "boot": st.get("boot"),
                "update": self.updater.state, "announce": self.announce, "started": st.get("started"),
                "restarts": (self.state.get("restarts") or [])[-10:]}

    async def broadcast(self, msg):
        data = json.dumps(msg)
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:  # noqa
                self.clients.discard(ws)

    async def broadcast_kind(self, kind):
        if kind == "jobs":
            await self.broadcast({"type": "jobs"})
            await self.broadcast(self.status_msg())

    async def log(self, text):
        log.info(text)
        await self.broadcast({"type": "log", "t": time.time(), "text": text})

    # ---------------------------------------------------------------- helpers
    def program(self, job):
        p = self.programs.get(job["id"])
        if p is None:
            p = load_program(self.store, job)
            self.programs[job["id"]] = p
            while len(self.programs) > 12:
                self.programs.popitem(last=False)
        return p

    def summary(self, job):
        return {k: job[k] for k in ("id", "name", "created", "updated", "state", "archived", "source", "size",
                                    "offset", "paper", "stats", "progress", "warnings", "log", "reprint_of", "printed",
                                    "pens") if k in job}

    def default_offset(self, program, paper):
        b = program.bbox()
        return {"x": round((paper["w"] - (b[2] - b[0])) / 2 - b[0], 1),
                "y": round((paper["h"] - (b[3] - b[1])) / 2 - b[1], 1)}

    def _save_thumb(self, job, program):
        (self.store.dir(job["id"]) / "thumb.png").write_bytes(geometry.thumbnail(program, pens=self.pens(job, program)))

    @staticmethod
    def pens(job, program):
        return job_pens(job, program)

    def require_idle_for_manual(self):
        if self.spooler.busy():
            raise HTTPException(409, "a job is printing: pause or stop it first")
        if self.cal.busy():
            raise HTTPException(409, "calibration is running: stop it first")

    async def cmd(self, *lines):
        out = []
        try:
            for line in lines:
                r = await self.link.command(line)
                out.append(r)
                if not r.startswith("ok"):
                    raise HTTPException(409, r.removeprefix("error: "))
        except NotConnected as e:
            raise HTTPException(503, str(e))
        return out


hub = None


@asynccontextmanager
async def lifespan(app):
    global hub
    hub = Hub()
    hub.link.start()
    try:
        await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: firmware.AnnounceProtocol(hub), local_addr=("0.0.0.0", int(hub.settings["announce_port"])))
    except OSError as e:
        log.warning("can't listen for plotter announcements on UDP %s: %s", hub.settings["announce_port"], e)
    hub.printer.start()
    log.info("hub up: plotter at %s:%s, data in %s", *hub.link.addr, hub.data)
    yield
    await hub.printer.stop()
    if hub.spooler.busy():
        hub.spooler.task.cancel()
    hub.pool.shutdown(cancel_futures=True)


app = FastAPI(title="Polar Plot hub", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=2000)


# ===================================================================== state
@app.get("/api/state")
async def state():
    return {"settings": hub.settings.data, "papers": PAPERS, "pen_types": pen_presets(hub.settings), "media": MEDIA,
            **hub.status_msg()}


# ===================================================================== pen presets
@app.get("/api/pens")
async def get_pens():
    return pen_presets(hub.settings)


def _clean_pen(v):
    v = dict(v)
    migrate_speeds(v)                       # a page from before speeds were mm/s may still send "feed"
    out = {}
    for k, d in PEN_FIELDS.items():
        if k not in v:
            continue
        x = v[k]
        if isinstance(d, bool):
            out[k] = bool(x)
        elif isinstance(d, list):
            out[k] = [m for m in (x or []) if m in MEDIA]
        elif isinstance(d, float):
            out[k] = max(0.0, float(x or 0))
        elif k == "speed":
            out[k] = "" if x in (None, "") else round(max(MIN_SPEED, float(x)), 2)
        else:
            out[k] = str(x or "")[:80]
    if "width" in out:
        out["width"] = max(0.05, out["width"])
    if "lift" in out:
        out["lift"] = float(min(600, round(out["lift"])))
    return out


async def _pens_changed():
    await hub.broadcast({"type": "pens", "pens": pen_presets(hub.settings)})


@app.put("/api/pens/{key}")
async def put_pen(key: str, v: dict = Body(...)):
    """Make or change a pen preset (a built-in one's changes are kept apart, so it can be reset)."""
    key = re.sub(r"[^a-z0-9-]+", "-", key.lower()).strip("-")[:40]
    if not key:
        raise HTTPException(400, "the pen needs a name")
    own = dict(hub.settings.data.get("pen_presets") or {})
    pen = _clean_pen(v)
    if key in PEN_TYPES:                          # only keep what differs from the built-in defaults
        base = {**PEN_FIELDS, **PEN_TYPES[key]}
        pen = {k: x for k, x in pen.items() if base.get(k) != x and k != "base"}
    elif not pen.get("label"):
        raise HTTPException(400, "the pen needs a name")
    own[key] = pen
    hub.settings.data["pen_presets"] = own          # replace, don't merge (fields can be cleared)
    hub.settings.save()
    await _pens_changed()
    return pen_presets(hub.settings)[key]


@app.delete("/api/pens/{key}")
async def delete_pen(key: str):
    """Delete one of the user's pens, or put a built-in one back to its defaults."""
    own = dict(hub.settings.data.get("pen_presets") or {})
    own.pop(key, None)
    hub.settings.data["pen_presets"] = own
    hub.settings.save()
    await _pens_changed()
    return {"ok": True}


@app.get("/api/pens/{key}/testcard")
async def pen_testcard_legend(key: str):
    """What the pen's test card has on it (the values behind each mark), without making one."""
    pr = pen_presets(hub.settings).get(key)
    if not pr:
        raise HTTPException(404, "no such pen")
    return testcard.legend(pr, hub.settings["speeds"])


@app.post("/api/pens/{key}/testcard")
async def pen_testcard(key: str, req: dict = Body(default={})):
    """Make the pen's test card as a job (A5 landscape, on the default paper's spot), as a draft."""
    pr = pen_presets(hub.settings).get(key)
    if not pr:
        raise HTTPException(404, "no such pen")
    text, lg = testcard.card(pr["label"], pr, hub.settings["speeds"])
    program = await asyncio.get_running_loop().run_in_executor(None, normalise, text)
    cur = hub.settings["paper"]
    paper = {"preset": "A5 landscape", "w": testcard.W, "h": testcard.H, "x": cur.get("x", 150.0), "y": cur.get("y", 150.0),
             "thickness": 0.0, "media": "printer"}          # pens are measured on 80 gsm printer paper
    pen = {"color": pr.get("color") or "#232629", "width": pr["width"], "name": pr["label"], "type": key,
           "line": lg["line"], "label": pr["label"]}
    job = hub.store.create(f"Test card: {pr['label']}", {"type": "gcode", "testcard": key}, program,
                           {"w": testcard.W, "h": testcard.H}, {"x": 0.0, "y": 0.0}, paper, {"pens": [pen]})
    hub._save_thumb(job, program)
    await hub.broadcast_kind("jobs")
    return {"job": hub.summary(job), "legend": lg}


def media_of(paper):
    """The paper type's factors (bleed, dry) for the pipeline: printer paper is the reference (x1)."""
    m = MEDIA.get((paper or {}).get("media") or DEFAULT_MEDIA, MEDIA[DEFAULT_MEDIA])
    return {"bleed": m["bleed"], "dry": m["dry"]}


def order_cautions(program, pens):
    """Pens drawn over other pens' ink, where the ink can't take it -> [{text, earlier, later}] (pen indices).
    A solvent pen over anything lifts and smears it (draw it first); a wet pen over another wet,
    water-based pen's lines can bleed into them. Ink pens crossing, or anything over a solvent pen, is fine."""
    presets = pen_presets(hub.settings)
    prof = lambda i: presets.get((pens[i] if 0 <= i < len(pens) else {}).get("type") or "") or {}
    name = lambda i: (pens[i].get("name") or prof(i).get("label") or f"pen {i + 1}") if 0 <= i < len(pens) else f"pen {i + 1}"
    out = []
    for a, c, mm2 in geometry.pen_overlaps(program, pens):
        pa, pc = prof(a), prof(c)
        where = f"about {mm2 / 100:.1f} cm²" if mm2 >= 100 else f"about {mm2:.0f} mm²"
        if pc.get("solvent"):
            out.append({"earlier": a, "later": c, "fix": "first",
                        "text": f"{name(c)} goes over {name(a)} ({where}): its solvent ink can lift and smear what's under it. Draw {name(c)} first."})
        elif pc.get("wet") and pa.get("wet") and not pa.get("solvent"):
            out.append({"earlier": a, "later": c, "fix": None,
                        "text": f"{name(c)} goes over {name(a)} ({where}): wet ink on water-based ink can bleed into it."})
    return out


def cautions(job):
    """Things to know before printing (not reasons it can't): a pen on a paper type it doesn't suit."""
    media = job["paper"].get("media") or DEFAULT_MEDIA
    m = MEDIA.get(media, {})
    presets = pen_presets(hub.settings)
    out = []
    for pen in job.get("pens") or []:
        pr = presets.get(pen.get("type") or "")
        if not pr:
            continue
        if pr.get("papers") and media not in pr["papers"]:
            why = (" wet ink sits on top and may bead or smear" if m.get("glossy") and float(pr.get("dry") or 0) > 0
                   else " the texture may skip or wear a fine nib" if m.get("rough") and float(pr.get("width") or 1) < 0.5
                   else "")
            out.append(f"{pr['label']} isn't set up for {m.get('label', media).lower()}:{why or ' check it on a scrap first'}.")
    try:
        out += [c["text"] for c in order_cautions(hub.program(job), job.get("pens") or [])]
    except Exception:  # noqa
        pass
    return list(dict.fromkeys(out))


async def regenerate(job):
    """Make a job's drawing again from its source (a picture or a drawing), e.g. for another paper type.
    A test part is made from its whole job's source again, and cut to its box again."""
    src = job.get("source") or {}
    loop = asyncio.get_running_loop()
    origin = geometry.origin(job["paper"], job["offset"])
    rect = None
    if src.get("type") == "part":
        rect = src["rect"]
        origin = (origin[0] - rect["x"], origin[1] - rect["y"])     # where the whole's corner would be
        src = src.get("whole") or {}
    if src.get("type") == "image":
        path = image_path(src.get("image_id"))
        if not path:
            raise HTTPException(404, "the job's picture has gone")
        params = dict(src["params"])
        params["inks"] = with_profiles(params.get("inks"))
        if isinstance(params.get("drawing"), dict):
            params["drawing"] = dict(params["drawing"], pen=with_profiles([params["drawing"].get("pen") or {}])[0])
        params["speed"], params["travel_speed"] = float(hub.settings["speeds"]["draw"]), float(hub.settings["speeds"]["travel"])
        params["media"] = media_of(job["paper"])
        ox, oy = origin
        motors = hub.link.motors()
        m = motors[0] if params.get("anchor", "left") == "left" else motors[1]
        text, info = await loop.run_in_executor(hub.pool, pipeline.generate, str(path), params, (m[0] - ox, m[1] - oy))
    elif src.get("type") == "drawing":
        doc = dict(src["doc"])
        doc["pen"] = with_profiles([doc.get("pen") or {}])[0]
        doc["media"] = media_of(job["paper"])
        text, info = await loop.run_in_executor(None, drawing.generate, doc, hub.settings["speeds"])
    else:
        return False                                  # G-code: what it is, it stays
    if rect:
        text = clip_text(text, rect["x"], rect["y"], rect["w"], rect["h"])
    program = await loop.run_in_executor(None, normalise, text)
    hub.store.replace_program(job, program)
    hub.programs.pop(job["id"], None)
    job["pens"] = info["pens"]
    hub._save_thumb(job, program)
    return True


@app.post("/api/jobs/{jid}/part")
async def test_part(jid: str, req: dict = Body(...)):
    """A test print of part of a job: {rect: {x, y, w, h} (the job's drawing mm)}. A new draft of
    just what the whole draws in that box, cut from its program as it stands (the same lines, detail,
    pens and speeds), on paper the box's size, put on the board where that part of the whole would be."""
    job = _job(jid)
    r = req.get("rect") or {}
    try:
        rect = {k: round(float(r[k]), 2) for k in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "a part needs a box: x, y, w, h")
    if rect["w"] < 2 or rect["h"] < 2:
        raise HTTPException(400, "that box is too small")
    loop = asyncio.get_running_loop()
    text = await loop.run_in_executor(None, clip_text, hub.store.program_text(job), rect["x"], rect["y"], rect["w"], rect["h"])
    program = await loop.run_in_executor(None, normalise, text)
    if not program.strokes:
        raise HTTPException(400, "nothing is drawn in that box")
    whole = job["source"].get("whole") if job["source"].get("type") == "part" else job["source"]
    if job["source"].get("type") == "part":                  # a part of a part: a part of the whole
        o = job["source"]["rect"]
        rect_whole = dict(rect, x=round(rect["x"] + o["x"], 2), y=round(rect["y"] + o["y"], 2))
    else:
        rect_whole = rect
    src = {"type": "part", "of": job["id"], "of_name": job["name"], "rect": rect_whole, "whole": whole}
    ox, oy = geometry.origin(job["paper"], job["offset"])
    paper = {**job["paper"], "preset": "Custom", "w": rect["w"], "h": rect["h"],
             "x": round(ox + rect["x"], 1), "y": round(oy + rect["y"], 1)}
    pens = hub.pens(job, hub.program(job))
    new = hub.store.create(f'{job["name"]} (test part)', src, program, {"w": rect["w"], "h": rect["h"]},
                           {"x": 0.0, "y": 0.0}, paper, {"pens": pens})
    hub._save_thumb(new, program)
    if (whole or {}).get("image_id"):
        keep_source(new, whole["image_id"])
    hub.store.add_log(new, f'test part of “{job["name"]}”: {rect["w"]:g} × {rect["h"]:g} mm at ({rect["x"]:g}, {rect["y"]:g})')
    await hub.broadcast_kind("jobs")
    return hub.summary(new)


@app.post("/api/jobs/{jid}/media")
async def set_media(jid: str, req: dict = Body(...)):
    """The paper type it'll be printed on: the drawing is made again for it (how far ink spreads, how
    long it takes to dry)."""
    job = _job(jid)
    if job["state"] in ("printing", "paused"):
        raise HTTPException(409, "the job is printing")
    media = str(req.get("media") or DEFAULT_MEDIA)
    if media not in MEDIA:
        raise HTTPException(400, "no such paper type")
    if (job["paper"].get("media") or DEFAULT_MEDIA) != media:
        job["paper"] = dict(job["paper"], media=media)
        if await regenerate(job) and job["state"] in RESUMABLE:
            job["state"] = "draft"
            job["progress"] = dict(lines_done=0, started=None, finished=None)
        hub.store.add_log(job, f"paper type: {MEDIA[media]['label']}")
        hub.store.save(job)
        await hub.broadcast_kind("jobs")
    return await get_job(jid)


def with_profiles(inks):
    """Each named pen gets its preset's current profile (the pipeline follows it)."""
    presets = pen_presets(hub.settings)
    out = []
    for ink in inks or []:
        ink = dict(ink)
        pr = presets.get(ink.get("type") or "")
        if pr:
            ink["profile"] = {k: v for k, v in pr.items() if k not in ("builtin", "changed", "base")}
        else:
            ink.pop("profile", None)
        out.append(ink)
    return out


@app.get("/api/settings")
async def get_settings():
    return hub.settings.data


@app.put("/api/settings")
async def put_settings(upd: dict = Body(...)):
    old_addr = hub.link.addr
    old_printer = json.dumps([hub.settings["printer"], hub.settings["board"]], sort_keys=True)
    # kept by their own endpoints: a Settings page holding an old copy mustn't bring back what was removed
    for k in ("pen_presets", "last_pen"):
        upd.pop(k, None)
    migrate_settings(upd)                   # "feeds" in mm/min from a page loaded before speeds were mm/s
    hub.settings.update(upd)
    if hub.link.addr != old_addr:
        hub.link.reconnect()
    if json.dumps([hub.settings["printer"], hub.settings["board"]], sort_keys=True) != old_printer:
        await hub.printer.restart()
    await hub.broadcast({"type": "settings", "settings": hub.settings.data})
    return hub.settings.data


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    hub.clients.add(websocket)
    try:
        await websocket.send_text(json.dumps(hub.status_msg()))
        while True:
            await websocket.receive_text()          # clients don't send anything; keeps it open
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(websocket)


# ===================================================================== manual control
@app.post("/api/plotter/jog")
async def jog(dx: float = Body(...), dy: float = Body(...), speed: float = Body(None)):
    hub.require_idle_for_manual()
    sp = speed or hub.settings["jog"]["speed"]
    return {"reply": (await hub.cmd(f"JOG {dx:g} {dy:g} {sp:g}"))[-1]}


FREE_MAX_MM = 50.0            # longest free belt move: the firmware's CORD blocks until done, so keep each short
FREE_SPEED = 20.0             # mm/s of belt


@app.post("/api/plotter/free-jog")
async def free_jog(a: float = Body(...), b: float = Body(...), speed: float = Body(None)):
    """Move the belts by these lengths (mm, + = out), with no safe-area check and no need to know where
    the pen is: for getting a lost gondola to a spot you can read, then setting the position there."""
    hub.require_idle_for_manual()
    if max(abs(a), abs(b)) > FREE_MAX_MM:
        raise HTTPException(400, f"at most {FREE_MAX_MM:g} mm of belt per free move")
    sp = min(speed or FREE_SPEED, FREE_SPEED)
    # HOLD first: after a RELEASE the motors are off, and a belt move would do nothing
    return {"reply": (await hub.cmd("HOLD", f"CORD {a:g} {b:g} {sp:g}"))[-1]}


@app.post("/api/plotter/goto")
async def goto(x: float = Body(...), y: float = Body(...), frame: str = Body("board"), speed: float = Body(None),
               paper: dict = Body(None)):
    hub.require_idle_for_manual()
    if frame == "paper":
        p = paper or hub.settings["paper"]
        x, y = x + p["x"], y + p["y"]
    speed = speed or hub.settings["jog"].get("move", 40.0)
    return {"reply": (await hub.cmd("LIFT UP", f"GOTO {x:.2f} {y:.2f} {speed:g}"))[-1]}


@app.post("/api/plotter/set-pen")
async def set_pen(x: float = Body(...), y: float = Body(...)):
    hub.require_idle_for_manual()
    r = (await hub.cmd("HOLD", f"PEN {x:g} {y:g}"))[-1]   # hold it there: it may have been released
    hub.pen_ok = True
    await hub.broadcast(hub.status_msg())
    return {"reply": r}


@app.post("/api/plotter/confirm-pen")
async def confirm_pen():
    """The plotter restarted but the pen really is where it thinks: carry on."""
    hub.pen_ok = True
    await hub.broadcast(hub.status_msg())
    return {"ok": True}


@app.post("/api/plotter/cradle")
async def cradle(action: str = Body(..., embed=True)):
    """set: the gondola is sitting in its cup now, remember where. clear: forget it."""
    hub.require_idle_for_manual()
    if action not in ("set", "clear"):
        raise HTTPException(400, "action is set or clear")
    r = (await hub.cmd(f"CRADLE {action.upper()}"))[-1]
    await hub.log("cradle position saved" if action == "set" else "cradle forgotten")
    return json.loads(r[3:])


@app.post("/api/plotter/park")
async def park():
    hub.require_idle_for_manual()
    r = (await hub.cmd(f"PARK {float(hub.settings['cradle'].get('slack', 5.0)):g}"))[-1]
    await hub.log("parked in the cradle")
    return {"reply": r}


@app.post("/api/plotter/unpark")
async def unpark():
    hub.require_idle_for_manual()
    return {"reply": (await hub.cmd("UNPARK"))[-1]}


@app.post("/api/plotter/in-cradle")
async def in_cradle():
    """Manual reset: the gondola was sat in its cup by hand, both belts just taut."""
    hub.require_idle_for_manual()
    r = (await hub.cmd("INCRADLE"))[-1]
    hub.pen_ok = True
    await hub.log("pen position reset from the cradle")
    return {"reply": r}


@app.post("/api/plotter/paper-from-pen")
async def paper_from_pen():
    st = hub.link.status
    if not st or not st.get("pen"):
        raise HTTPException(409, "the plotter doesn't know where the pen is")
    hub.settings.update({"paper": {"x": round(st["pen"][0], 1), "y": round(st["pen"][1], 1)}})
    await hub.broadcast({"type": "settings", "settings": hub.settings.data})
    return hub.settings["paper"]


@app.post("/api/plotter/pen")
async def pen(down: bool = Body(..., embed=True)):
    hub.require_idle_for_manual()
    return {"reply": (await hub.cmd("LIFT DOWN" if down else "LIFT UP"))[-1]}


@app.post("/api/plotter/lift-extra")
async def lift_extra(extra: float = Body(..., embed=True)):
    """Lift the pen to a pen preset's height (its extra lift, servo us) to see how much clearance
    it gets. It stays at that height until a job sets the next pen's."""
    hub.require_idle_for_manual()
    r = await hub.cmd(f"LIFTEXTRA {max(0.0, min(600.0, extra)):g}", "LIFT UP")
    return {"reply": r[0]}


async def _servo():
    r = (await hub.cmd("SERVO"))[0]
    if r.strip() == "ok no servo":
        return None
    return json.loads(r[3:])


@app.get("/api/plotter/servo")
async def get_servo():
    """The pen-lift servo's saved positions (us): {gpio, up, down, down_ms, up_ms, extra} or null."""
    return await _servo()


@app.post("/api/plotter/servo/test")
async def servo_test(us: float = Body(..., embed=True)):
    """Ease the servo to a pulse width, unsaved: for finding the up and down positions."""
    hub.require_idle_for_manual()
    us = max(500.0, min(2500.0, us))
    return {"reply": (await hub.cmd(f"SERVOTEST {us:.0f} 300"))[0], "us": us}


@app.put("/api/plotter/servo")
async def put_servo(v: dict = Body(...)):
    """Save new up/down positions (us; the firmware keeps them), then lift the pen to the new up."""
    hub.require_idle_for_manual()
    cur = await _servo()
    if not cur:
        raise HTTPException(409, "no servo is set up: send SERVO gpio up_us down_us first")
    up, down = float(v.get("up", cur["up"])), float(v.get("down", cur["down"]))
    if not (500 <= up <= 2500 and 500 <= down <= 2500):
        raise HTTPException(400, "servo positions must be 500-2500 us")
    if abs(up - down) < 20:
        raise HTTPException(400, "up and down need to be at least 20 us apart")
    dms, ums = int(v.get("down_ms", cur["down_ms"])), int(v.get("up_ms", cur["up_ms"]))
    await hub.cmd(f"SERVO {cur['gpio']} {up:.0f} {down:.0f} {dms} {ums}", "LIFT UP")
    return await _servo()


@app.post("/api/plotter/command")
async def command(line: str = Body(..., embed=True)):
    hub.require_idle_for_manual()
    try:
        reply = await hub.link.command(line)
    except NotConnected as e:
        raise HTTPException(503, str(e))
    if line.split()[:1] == ["RELEASE"] or line.strip().upper() == "RELEASE":
        if reply.startswith("ok"):
            await hub.released()
    return {"reply": reply}


# ===================================================================== calibration
@app.get("/api/calibration")
async def cal_state():
    return hub.cal.state()


@app.post("/api/calibration/{action}")
async def cal_action(action: str, req: dict = Body(default={})):
    """start | cancel | measured {name, x, y} | fit | apply | speedtest | speedpick {speed}"""
    try:
        if action == "start":
            hub.require_idle_for_manual()
            await hub.cal.start()
        elif action == "cancel":
            await hub.cal.cancel()
        elif action == "measured":
            await hub.cal.measured(str(req.get("name")), req.get("x"), req.get("y"))
        elif action == "fit":
            await hub.cal.fit()
        elif action == "apply":
            hub.require_idle_for_manual()
            await hub.cal.apply()
            await hub.log("calibration applied")
        elif action == "speedtest":
            hub.require_idle_for_manual()
            await hub.cal.speed_start()
        elif action == "speedpick":
            await hub.cal.speed_pick(req.get("speed"))
            await hub.log(f"speed test: travel set to {float(req.get('speed')):g} mm/s")
        else:
            raise HTTPException(404)
    except (RuntimeError, NotConnected) as e:
        raise HTTPException(409, str(e))
    return hub.cal.state()


@app.post("/api/plotter/stop")
async def stop_all():
    """Stop everything: the active job (it can be resumed later) or any manual move."""
    if hub.cal.busy():
        await hub.cal.cancel()
    if hub.spooler.busy():
        await hub.spooler.stop()
    else:
        await hub.cmd("STOP", "LIFT UP")
    await hub.log("stopped")
    return {"ok": True}


@app.post("/api/plotter/pen-changed")
async def pen_changed():
    """The pen a multi-pen job asked for is in: carry on."""
    try:
        await hub.spooler.pen_changed()
    except StartRefused as e:
        raise HTTPException(409, str(e))
    return hub.spooler.info()


@app.post("/api/notify/test")
async def notify_test():
    err = await hub.notifier.send("test", "Polar Plot", "Notifications work. This is where pen changes will show up.")
    if err:
        raise HTTPException(502, f"the push URL didn't take it: {err}")
    return {"ok": True, "pushed": bool(hub.settings["notify"].get("url"))}


@app.post("/api/plotter/pause")
async def pause():
    try:
        await hub.spooler.pause()
    except StartRefused as e:
        raise HTTPException(409, str(e))
    return hub.spooler.info()


@app.post("/api/plotter/resume")
async def resume():
    try:
        await hub.spooler.resume()
    except StartRefused as e:
        raise HTTPException(409, str(e))
    return hub.spooler.info()


# ===================================================================== firmware
@app.get("/api/firmware")
async def firmware_info():
    return hub.firmware_info()


@app.post("/api/firmware/update")
async def firmware_update():
    try:
        hub.updater.start()
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return hub.updater.state


# ===================================================================== images and generation
@app.post("/api/images")
async def upload_image(file: UploadFile = File(...)):
    data = await file.read()
    gray = await asyncio.get_running_loop().run_in_executor(None, pipeline.decode_image, data)
    if gray is None:
        raise HTTPException(400, "that isn't an image I can read")
    iid = hashlib.sha1(data).hexdigest()[:16]
    cv2.imwrite(str(hub.data / "images" / f"{iid}.png"), gray)
    # the original upload, untouched (the working copy above is cut down to the pipeline's size)
    ext = (re.search(r"\.([A-Za-z0-9]{1,5})$", file.filename or "") or [None, "img"])[1].lower()
    (hub.data / "originals").mkdir(exist_ok=True)
    (hub.data / "originals" / f"{iid}.{ext}").write_bytes(data)
    write_source(iid, {"kind": "image", "file": f"originals/{iid}.{ext}", "name": file.filename})
    h, w = gray.shape[:2]
    colours = await asyncio.get_running_loop().run_in_executor(None, pipeline.palette_of, gray)
    return {"id": iid, "w": w, "h": h, "name": file.filename, "trim": pipeline.content_box(gray), "colours": colours}


# ----- PDFs (and SVGs, made into one-page PDFs): pick a page, and it's edited as a picture that also
# has its own exact lines
@app.post("/api/pdf")
async def upload_pdf(file: UploadFile = File(...)):
    data = await file.read()
    if documents.is_svg(data[:4096]):
        try:
            data = await asyncio.get_running_loop().run_in_executor(None, documents.svg_to_pdf, data)
        except ValueError as e:
            raise HTTPException(400, str(e))
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "that isn't a PDF or an SVG")
    pid = hashlib.sha1(data).hexdigest()[:16]
    d = hub.data / "pdfs"
    d.mkdir(exist_ok=True)
    (d / f"{pid}.pdf").write_bytes(data)
    (d / f"{pid}.name").write_text(file.filename or "document.pdf")
    try:
        pages = await asyncio.get_running_loop().run_in_executor(None, documents.pdf_info, d / f"{pid}.pdf")
    except Exception as e:  # noqa
        raise HTTPException(400, f"couldn't read that PDF: {e}")
    if not pages:
        raise HTTPException(400, "that PDF has no pages")
    return {"pdf_id": pid, "name": file.filename, "pages": pages}


def _pdf(pid):
    p = hub.data / "pdfs" / f"{pid}.pdf"
    if not pid.isalnum() or not p.exists():
        raise HTTPException(404, "that PDF has gone: load it again")
    return p


@app.get("/api/pdf/{pid}/thumb/{n}")
async def pdf_thumb(pid: str, n: int):
    png = await asyncio.get_running_loop().run_in_executor(None, documents.pdf_thumb, _pdf(pid), n)
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.post("/api/pdf/{pid}/page/{n}")
async def pdf_page(pid: str, n: int):
    """Page n as a picture to edit (like an uploaded image), with its own lines kept next to it."""
    loop = asyncio.get_running_loop()
    try:
        page = await loop.run_in_executor(hub.pool, documents.pdf_page, _pdf(pid), n)
    except ValueError as e:
        raise HTTPException(400, str(e))
    img = await loop.run_in_executor(None, pipeline.decode_image, page["png"])
    if img is None:
        raise HTTPException(400, "couldn't draw that page")
    iid = hashlib.sha1(page["png"]).hexdigest()[:16]
    cv2.imwrite(str(hub.data / "images" / f"{iid}.png"), img)
    pages = await loop.run_in_executor(None, documents.pdf_info, _pdf(pid))
    write_source(iid, {"kind": "pdf", "file": f"pdfs/{pid}.pdf", "page": n, "pages": len(pages),
                       "name": (hub.data / "pdfs" / f"{pid}.name").read_text() if (hub.data / "pdfs" / f"{pid}.name").exists() else None})
    pipeline.vector_file(hub.data / "images" / f"{iid}.png").write_text(json.dumps(
        {"w": page["w"], "h": page["h"], "v": page["v"], "colors": page["colors"], "fills": page["fills"],
         "paths": [np.round(q, 3).tolist() for q in page["paths"]]}))
    h, w = img.shape[:2]
    colours = await loop.run_in_executor(None, pipeline.palette_of, img)
    return {"id": iid, "w": w, "h": h, "trim": pipeline.content_box(img), "colours": colours,
            "vector": len(page["paths"]), "page": {"n": n, "w": page["w"], "h": page["h"]},
            "line_colours": sorted(set(page["colors"]), key=page["colors"].count, reverse=True)[:12],
            "fill_colours": pipeline.fill_colours(page)}


def image_path(iid):
    if not iid or not iid.isalnum():
        return None
    p = hub.data / "images" / f"{iid}.png"
    if p.exists():
        return p
    for job in hub.store.jobs.values():          # every image job keeps its own copy of its source
        q = hub.store.dir(job["id"]) / f"source-{iid}.png"
        if q.exists():
            return q
    return None


@app.get("/api/images/{iid}")
async def get_image(iid: str):
    p = image_path(iid)
    if not p:
        raise HTTPException(404)
    return Response(p.read_bytes(), media_type="image/png")


@app.get("/api/images/{iid}/info")
async def image_info(iid: str):
    """Size, and the part with something on it (what Trim keeps), for fitting it to paper."""
    p = image_path(iid)
    if not p:
        raise HTTPException(404)
    img = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise HTTPException(404)
    if img.ndim == 3 and img.shape[2] == 4:
        img = img[:, :, :3]
    h, w = img.shape[:2]
    out = {"id": iid, "w": w, "h": h, "trim": pipeline.content_box(img), "colours": pipeline.palette_of(img)}
    src = read_source(p)                         # where it came from: an uploaded image, or a PDF's page
    if src:
        out["source"] = {k: v for k, v in src.items() if k not in ("file", "path")}
        out["source"]["kept"] = bool(src.get("path") and src["path"].exists())
    vec = pipeline.load_vector(p)                # a PDF page: it has its own lines too
    if vec:
        out.update(vector=len(vec["paths"]), page={"w": vec["w"], "h": vec["h"]},
                   line_colours=sorted(set(vec["colors"]), key=vec["colors"].count, reverse=True)[:12],
                   fill_colours=pipeline.fill_colours(vec))
    return out


@app.get("/api/images/{iid}/subject")
async def image_subject(iid: str):
    """What Trim keeps once the subject is cut out, and the subject's colours. The first call for a
    picture runs the cut-out model (and, the very first time, downloads it); after that it's cached."""
    p = image_path(iid)
    if not p:
        raise HTTPException(404)
    try:
        return await asyncio.get_running_loop().run_in_executor(hub.pool, pipeline.subject_info, str(p))
    except Exception as e:  # noqa
        raise HTTPException(400, f"cut-out failed: {e}")


@app.get("/api/images/{iid}/subject.png")
async def image_subject_png(iid: str):
    """The picture with everything but its subject turned to paper."""
    p = image_path(iid)
    if not p:
        raise HTTPException(404)
    try:
        png = await asyncio.get_running_loop().run_in_executor(hub.pool, pipeline.subject_png, str(p))
    except Exception as e:  # noqa
        raise HTTPException(400, f"cut-out failed: {e}")
    return Response(png, media_type="image/png")


@app.post("/api/generate")
async def generate(req: dict = Body(...)):
    """Image + parameters + placement -> preview (kept for a while, so it can become a job)."""
    iid = str(req.get("image_id", ""))
    path = image_path(iid)
    if not path:
        raise HTTPException(404, "image not found")
    params = dict(req.get("params", {}))
    migrate_speeds(params)                       # from a page loaded before speeds were mm/s
    params["inks"] = with_profiles(params.get("inks"))
    if isinstance(params.get("drawing"), dict):
        params["drawing"] = dict(params["drawing"], pen=with_profiles([params["drawing"].get("pen") or {}])[0])
    params["media"] = media_of(req.get("paper"))  # the paper type it's set to be printed on
    speeds = hub.settings["speeds"]              # mm/s, global settings (a pen may set its own)
    params["speed"] = float(speeds.get("draw", 30.0))
    params["travel_speed"] = float(speeds.get("travel", 60.0))
    offset = req.get("offset") or {"x": 0.0, "y": 0.0}
    paper = req.get("paper") or hub.settings["paper"]
    ox, oy = geometry.origin(paper, offset)
    motors = hub.link.motors()
    m = motors[0] if params.get("anchor", "left") == "left" else motors[1]
    center = (m[0] - ox, m[1] - oy)
    loop = asyncio.get_running_loop()
    try:
        text, info = await loop.run_in_executor(hub.pool, pipeline.generate, str(path), params, center)
    except Exception as e:  # noqa
        raise HTTPException(400, f"generation failed: {e}")
    program = await loop.run_in_executor(None, normalise, text)
    pid = uuid.uuid4().hex[:12]
    size = {"w": float(params.get("width", 150)), "h": float(params.get("height", 200))}
    hub.previews[pid] = dict(program=program, params=params, image_id=iid, size=size, pens=info["pens"])
    while len(hub.previews) > 10:
        hub.previews.popitem(last=False)
    preview = program.preview(info["pens"])
    ranges = info.get("inks") or []
    if ranges and ranges[-1][2] == len(program.strokes):      # strokes per pen, for showing one pen alone
        preview["inks"] = ranges
    return {"preview_id": pid, "size": size, "preview": preview, "palette": info["palette"],
            "drawing": info.get("drawing"), "cautions": order_cautions(program, info["pens"]),
            "problems": geometry.problems(hub.settings, motors, paper, offset, program)}


@app.post("/api/draw")
async def draw(req: dict = Body(...)):
    """A drawing made on a blank page ({doc: {shapes, pen}, paper}) -> preview (kept for a while, so it
    can become a job), plus each shape's bounding box for picking shapes on the board."""
    doc = dict(req.get("doc") or {})
    migrate_speeds(doc)
    doc["pen"] = with_profiles([doc.get("pen") or {}])[0]
    doc["media"] = media_of(req.get("paper"))
    paper = req.get("paper") or hub.settings["paper"]
    loop = asyncio.get_running_loop()
    try:
        text, info = await loop.run_in_executor(None, drawing.generate, doc, hub.settings["speeds"])
    except Exception as e:  # noqa
        raise HTTPException(400, f"drawing failed: {e}")
    program = await loop.run_in_executor(None, normalise, text)
    pid = uuid.uuid4().hex[:12]
    size = {"w": float(paper.get("w", 210)), "h": float(paper.get("h", 297))}
    params = {"inks": [doc.get("pen") or {}]}                 # so the hub remembers the pen
    hub.previews[pid] = dict(program=program, params=params, image_id=None, size=size, pens=info["pens"],
                             source={"type": "drawing", "doc": doc})
    while len(hub.previews) > 10:
        hub.previews.popitem(last=False)
    return {"preview_id": pid, "preview": program.preview(info["pens"]), "boxes": info["boxes"], "hints": info["hints"]}


@app.get("/api/fonts")
async def fonts():
    """The lettering fonts: [{key, label, kind: stroke | outline, group}]."""
    return drawing.font_list()


# ===================================================================== jobs
@app.get("/api/jobs")
async def list_jobs():
    return [hub.summary(j) for j in hub.store.listing()]


@app.post("/api/jobs")
async def create_job(req: dict = Body(...)):
    """Make a job from a generated preview: {preview_id, name, offset}. It's a draft until printed."""
    pv = hub.previews.get(req.get("preview_id"))
    if not pv:
        raise HTTPException(404, "that preview has expired: generate it again")
    program = pv["program"]
    paper = req.get("paper") or dict(hub.settings["paper"])
    src = pv.get("source") or {"type": "image", "image_id": pv["image_id"], "params": pv["params"]}
    job = hub.store.create(req.get("name") or ("drawing" if src["type"] == "drawing" else "image"), src, program,
                           pv["size"], req.get("offset") or hub.default_offset(program, paper), paper, {"pens": pv["pens"]})
    hub._save_thumb(job, program)
    if pv.get("image_id"):
        keep_source(job, pv["image_id"])
    remember_paper(paper)
    remember_pen(pv["params"])
    await hub.broadcast({"type": "settings", "settings": hub.settings.data})
    await hub.broadcast_kind("jobs")
    return hub.summary(job)


@app.post("/api/jobs/upload")
async def upload_gcode(file: UploadFile = File(...), name: str = Form(None), flip_y: bool = Form(False),
                       ):
    text = (await file.read()).decode(errors="replace")
    program = await asyncio.get_running_loop().run_in_executor(None, normalise, text, flip_y)
    if not program.lines:
        raise HTTPException(400, "no moves found in that file")
    b = program.bbox()
    paper = dict(hub.settings["paper"])
    job = hub.store.create(name or Path(file.filename or "upload").stem, {"type": "gcode", "file": file.filename,
                           "flip_y": flip_y}, program, {"w": round(b[2] - b[0], 1), "h": round(b[3] - b[1], 1)},
                           hub.default_offset(program, paper), paper, {"pens": default_pens(program.pens_used())})
    hub._save_thumb(job, program)
    await hub.broadcast_kind("jobs")
    return hub.summary(job)


# ===================================================================== network printer
def _media_mm(media, media_col):
    """IPP media name ("iso_a4_210x297mm", "na_letter_8.5x11in", "custom_..._100x150mm") or a
    media-col with media-size -> (w, h) in mm, portrait, or None."""
    m = re.search(r"x-dimension=(\d+)\s+y-dimension=(\d+)", media_col or "")
    if m:
        return sorted((int(m.group(1)) / 100.0, int(m.group(2)) / 100.0))
    m = re.search(r"_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(mm|in)$", media or "")
    if m:
        k = 25.4 if m.group(3) == "in" else 1.0
        return sorted((float(m.group(1)) * k, float(m.group(2)) * k))
    return None


def _paper_for(w, h):
    """A paper dict for a w x h mm sheet: the preset it matches, placed where the current paper is
    if it's the same size, otherwise centred across the board at the current paper's height."""
    cur = hub.settings["paper"]
    preset = next((k for k, v in PAPERS.items() if v and abs(v[0] - w) < 2 and abs(v[1] - h) < 2), "Custom")
    if preset != "Custom":
        w, h = PAPERS[preset]
    if abs(cur["w"] - w) < 2 and abs(cur["h"] - h) < 2:
        x, y = cur["x"], cur["y"]
    else:
        bw, bh = hub.settings["board"]["w"], hub.settings["board"]["h"]
        x, y = round(max(0.0, (bw - w) / 2), 1), round(max(0.0, min(cur["y"], bh - h)), 1)
    return {"preset": preset, "w": float(w), "h": float(h), "x": x, "y": y}


@app.post("/api/print")
async def print_document(file: UploadFile = File(...), content_type: str = Form(""), name: str = Form(""),
                         media: str = Form(""), media_col: str = Form(""), orientation: str = Form(""),
                         quality: str = Form(""), optimize: str = Form(""), user: str = Form("")):
    """A printed document (from the network printer, or anything else that POSTs one): each page
    becomes a draft job on paper of the printed size: never started by itself."""
    cfg = hub.settings["printer"]
    loop = asyncio.get_running_loop()
    with tempfile.NamedTemporaryFile(dir=hub.data, suffix=".print") as tmp:
        tmp.write(await file.read())
        tmp.flush()
        try:
            pages = await loop.run_in_executor(hub.pool, documents.convert, tmp.name, content_type)
        except Exception as e:  # noqa
            raise HTTPException(400, f"couldn't read that document: {e}")
    if not pages:
        raise HTTPException(400, "that document has no pages")
    base = re.sub(r"\.(pdf|png|jpe?g|pwg|urf)$", "", (name or "").strip(), flags=re.I) or "printed page"
    sheet = _media_mm(media, media_col)
    speeds = hub.settings["speeds"]
    made = []
    for i, page in enumerate(pages, 1):
        pw, ph = page.get("w"), page.get("h")
        w, h = sheet or (sorted((pw, ph)) if pw and ph else (210.0, 297.0))
        landscape = (pw and ph and pw > ph * 1.02) or (not (pw and ph) and orientation in ("landscape", "reverse-landscape"))
        if landscape:
            w, h = h, w
        paper = _paper_for(w, h)
        title = base if len(pages) == 1 else f"{base} (page {i})"
        extra = {"printed": {"by": user, "format": content_type, "media": media}}
        if page["kind"] == "vector":
            if not page["paths"]:
                continue
            sx, sy = (paper["w"] / pw, paper["h"] / ph) if pw and ph else (1.0, 1.0)
            s = min(sx, sy)                      # a page that doesn't match the sheet is scaled to fit it
            paths = [p * s for p in page["paths"]]
            text = await loop.run_in_executor(None, _vector_gcode, paths, float(speeds["draw"]), float(speeds["travel"]))
            program = await loop.run_in_executor(None, normalise, text)
            b = program.bbox()
            job = hub.store.create(title, {"type": "gcode", "file": f"{base}.pdf", "flip_y": False, "printed": True},
                                   program, {"w": round(b[2] - b[0], 1), "h": round(b[3] - b[1], 1)},
                                   {"x": 0.0, "y": 0.0}, paper, extra)
        else:
            gray = page["gray"]
            gray = await loop.run_in_executor(None, _page_image, gray)
            ok, png = cv2.imencode(".png", gray)
            iid = hashlib.sha1(png.tobytes()).hexdigest()[:16]
            (hub.data / "images" / f"{iid}.png").write_bytes(png.tobytes())
            style = cfg.get("style", "auto")
            if style == "auto":
                style = documents.auto_style(gray)
            # a rendered page already has its margins; a bare photo gets the printer's
            margin = 0.0 if page.get("w") else float(cfg.get("margin", 10.0))
            params = dict(pipeline.DEFAULT_PARAMS, mode=style, width=paper["w"], height=paper["h"], margin=margin,
                          levels=2 if style == "contour" else 4, simplify=0.5 if style == "contour" else 1.0,
                          speed=float(speeds["draw"]), travel_speed=float(speeds["travel"]))
            m = hub.link.motors()[0]
            center = (m[0] - paper["x"], m[1] - paper["y"])
            try:
                text, info = await loop.run_in_executor(hub.pool, pipeline.generate,
                                                        str(hub.data / "images" / f"{iid}.png"), params, center)
            except Exception as e:  # noqa
                raise HTTPException(400, f"couldn't turn page {i} into lines: {e}")
            program = await loop.run_in_executor(None, normalise, text)
            if not program.lines or not program.strokes:
                continue                         # a blank page
            job = hub.store.create(title, {"type": "image", "image_id": iid, "params": params}, program,
                                   {"w": paper["w"], "h": paper["h"]}, {"x": 0.0, "y": 0.0}, paper,
                                   dict(extra, pens=info["pens"]))
            keep_source(job, iid)
        hub._save_thumb(job, program)
        made.append(hub.summary(job))
    if not made:
        raise HTTPException(400, "nothing to draw: the pages are blank")
    await hub.log(f"printed: {base} ({len(made)} page{'s' if len(made) != 1 else ''}) saved as drafts")
    await hub.broadcast_kind("jobs")
    return made


def _vector_gcode(paths, speed, travel):        # mm/s
    import img2gcode as ig
    ordered = ig.order_paths([np.asarray(p, float) for p in paths if len(p) >= 2])
    return "\n".join(ig.op_text(o) for o in ig.program_ops(ordered, speed, travel))


def _page_image(gray):
    """Page bitmaps arrive at 300 dpi; the image pipeline works at up to MAX_PX."""
    return pipeline.ig.limit_size(gray, pipeline.MAX_PX)


def write_source(iid, info):
    pipeline.source_file(hub.data / "images" / f"{iid}.png").write_text(json.dumps(info))


def read_source(image_png):
    """The picture's .src.json, with "path": the original file (wherever it's kept), or None."""
    f = pipeline.source_file(image_png)
    if not f.exists():
        return None
    try:
        src = json.loads(f.read_text())
    except ValueError:
        return None
    name = src.get("file") or ""
    src["path"] = (hub.data / name) if "/" in name else (f.parent / name if name else None)
    return src


@app.post("/api/images/{iid}/pdf")
async def reopen_pdf(iid: str):
    """The PDF a picture's page came from, ready to choose a page again: like uploading it."""
    p = image_path(iid)
    src = read_source(p) if p else None
    if not src or src.get("kind") != "pdf" or not src["path"] or not src["path"].exists():
        raise HTTPException(404, "the PDF this came from isn't kept")
    data = src["path"].read_bytes()
    pid = hashlib.sha1(data).hexdigest()[:16]
    d = hub.data / "pdfs"
    d.mkdir(exist_ok=True)
    if not (d / f"{pid}.pdf").exists():
        (d / f"{pid}.pdf").write_bytes(data)
    if src.get("name"):
        (d / f"{pid}.name").write_text(src["name"])
    pages = await asyncio.get_running_loop().run_in_executor(None, documents.pdf_info, d / f"{pid}.pdf")
    return {"pdf_id": pid, "name": src.get("name") or "document.pdf", "pages": pages, "current": src.get("page")}


def keep_source(job, iid):
    p = image_path(iid)
    if p:
        dest = hub.store.dir(job["id"]) / f"source-{iid}.png"
        if not dest.exists():
            dest.write_bytes(p.read_bytes())
        # where it came from, and the original itself (an uploaded image, or the whole PDF), go with the job
        src = read_source(p)
        sdest = pipeline.source_file(dest)
        if src and not sdest.exists():
            orig = src.pop("path")
            if orig and orig.exists():
                local = f"original-{orig.name}"
                if not (dest.parent / local).exists():
                    (dest.parent / local).write_bytes(orig.read_bytes())
                src["file"] = local
            sdest.write_text(json.dumps(src))
        vec, vdest = pipeline.vector_file(p), pipeline.vector_file(dest)       # a PDF page's own lines
        if vec.exists() and not vdest.exists():
            vdest.write_bytes(vec.read_bytes())


def remember_paper(paper):
    """The paper of the last job made becomes the default for the next one."""
    # thickness isn't remembered: it's set per print, and is 0 (paper) unless said otherwise
    hub.settings.update({"paper": {k: paper[k] for k in ("preset", "w", "h", "x", "y") if k in paper}})


def remember_pen(params):
    """The first pen of the last image job made: the next new job starts with it."""
    inks = params.get("inks") or []
    if inks and isinstance(inks[0], dict):
        pen = {k: v for k, v in inks[0].items() if k not in ("source", "picks", "_i")}
        hub.settings.update({"last_pen": None})          # replace, don't merge with the old one
        hub.settings.update({"last_pen": pen})


def _job(jid):
    job = hub.store.get(jid)
    if not job:
        raise HTTPException(404, "no such job")
    return job


@app.get("/api/jobs/{jid}")
async def get_job(jid: str):
    job = _job(jid)
    out = hub.summary(job)
    out["problems"] = geometry.problems(hub.settings, hub.link.motors(), job["paper"], job["offset"], hub.program(job))
    out["cautions"] = cautions(job)
    return out


@app.get("/api/jobs/{jid}/preview")
async def job_preview(jid: str):
    job = _job(jid)
    program = hub.program(job)
    return program.preview(hub.pens(job, program))


@app.get("/api/jobs/{jid}/thumb.png")
async def job_thumb(jid: str):
    p = hub.store.dir(_job(jid)["id"]) / "thumb.png"
    return Response(p.read_bytes() if p.exists() else b"", media_type="image/png",
                    headers={"Cache-Control": "max-age=3600"})


@app.get("/api/jobs/{jid}/gcode")
async def job_gcode(jid: str):
    job = _job(jid)
    return PlainTextResponse(hub.store.program_text(job), headers={
        "Content-Disposition": f'attachment; filename="{job["name"]}.gcode"'})


@app.patch("/api/jobs/{jid}")
async def patch_job(jid: str, upd: dict = Body(...)):
    job = _job(jid)
    if job["state"] in ("printing", "paused"):
        raise HTTPException(409, "the job is printing")
    if "name" in upd:
        job["name"] = str(upd["name"])[:120]
    if "offset" in upd:
        job["offset"] = {"x": float(upd["offset"]["x"]), "y": float(upd["offset"]["y"])}
    if "paper" in upd:
        p = upd["paper"]
        job["paper"] = {"preset": p.get("preset", "Custom"), **{k: float(p[k]) for k in ("w", "h", "x", "y")},
                        "thickness": max(0.0, float(p.get("thickness") or 0.0)),
                        **({"media": p["media"]} if p.get("media") in MEDIA else
                           {"media": job["paper"]["media"]} if job["paper"].get("media") else {})}
        remember_paper(job["paper"])
        await hub.broadcast({"type": "settings", "settings": hub.settings.data})
    if "pens" in upd:                            # colours, widths and names (a G-code job's pens)
        job["pens"] = [{"color": str(q.get("color") or "#232629")[:9], "width": max(0.05, float(q.get("width") or 0.5)),
                        "name": str(q.get("name") or "")[:60]} for q in upd["pens"]][:16]
        hub._save_thumb(job, hub.program(job))
    if ("offset" in upd or "paper" in upd) and job["state"] in RESUMABLE:
        job["state"] = "draft"                   # moved: the old resume point no longer means anything
        job["progress"] = dict(lines_done=0, started=None, finished=None)
    hub.store.save(job)
    await hub.broadcast_kind("jobs")
    return hub.summary(job)


@app.put("/api/jobs/{jid}/program")
async def replace_program(jid: str, req: dict = Body(...)):
    """Edited image job: {preview_id, name, paper, offset}."""
    job = _job(jid)
    if job["state"] in ("printing", "paused"):
        raise HTTPException(409, "the job is printing")
    pv = hub.previews.get(req.get("preview_id"))
    if not pv:
        raise HTTPException(404, "that preview has expired: generate it again")
    program = pv["program"]
    hub.store.replace_program(job, program)
    hub.programs.pop(jid, None)
    job["source"] = pv.get("source") or {"type": "image", "image_id": pv["image_id"], "params": pv["params"]}
    job["size"] = pv["size"]
    job["pens"] = pv["pens"]
    job["name"] = str(req.get("name") or job["name"])[:120]
    if req.get("offset"):
        job["offset"] = {"x": float(req["offset"]["x"]), "y": float(req["offset"]["y"])}
    if req.get("paper"):
        job["paper"] = dict(req["paper"])
        remember_paper(job["paper"])
    remember_pen(pv["params"])
    await hub.broadcast({"type": "settings", "settings": hub.settings.data})
    if job["state"] in RESUMABLE or job["state"] == "done":
        job["state"] = "draft"
    hub.store.add_log(job, "edited")
    hub.store.save(job)
    hub._save_thumb(job, program)
    if pv.get("image_id"):
        keep_source(job, pv["image_id"])
    await hub.broadcast_kind("jobs")
    return hub.summary(job)


@app.post("/api/jobs/{jid}/{action}")
async def job_action(jid: str, action: str, body: dict = Body(None)):
    job = _job(jid)
    st = job["state"]
    if action == "start":                      # print a draft from the top
        if st != "draft":
            raise HTTPException(409, f"the job is {st}: only a draft can be printed (reprint it for a fresh copy)")
        if job.get("archived"):
            job["archived"] = False
        await _start(job, 0)
    elif action in ("archive", "unarchive"):   # out of the way, not gone
        if st in ("printing", "paused"):
            raise HTTPException(409, "the job is printing")
        job["archived"] = action == "archive"
        hub.store.save(job, touch=False)
    elif action == "resume":
        if st not in RESUMABLE:
            raise HTTPException(409, f"the job is {st}, not resumable")
        line = int((body or {}).get("from_line", job["progress"]["lines_done"]))
        await _start(job, line)
    elif action == "duplicate":
        program = hub.program(job)
        new = hub.store.create(job["name"] + " (copy)", job["source"], program, job["size"], dict(job["offset"]),
                               dict(job["paper"]), {"pens": hub.pens(job, program)})
        hub._save_thumb(new, program)
        if job["source"].get("image_id"):
            keep_source(new, job["source"]["image_id"])
        await hub.broadcast_kind("jobs")
        return hub.summary(new)
    elif action == "reprint":                  # a fresh draft copy, ready to print; this one stays as history
        program = hub.program(job)
        new = hub.store.create(job["name"], job["source"], program, job["size"], dict(job["offset"]),
                               dict(job["paper"]), extra={"reprint_of": job["id"], "pens": hub.pens(job, program)})
        hub._save_thumb(new, program)
        if job["source"].get("image_id"):
            keep_source(new, job["source"]["image_id"])
        when = job["progress"].get("finished") or job["created"]
        hub.store.add_log(new, "reprint of the job from " + time.strftime("%d %b %Y %H:%M", time.localtime(when)))
        await hub.broadcast_kind("jobs")
        return hub.summary(new)
    elif action == "done":                     # mark finished by hand (e.g. after a manual fix-up)
        if st in ("printing", "paused"):
            raise HTTPException(409, "the job is printing")
        job["state"] = "done"
        hub.store.save(job)
    else:
        raise HTTPException(404, "unknown action")
    await hub.broadcast_kind("jobs")
    return hub.summary(job)


async def _start(job, line):
    if hub.cal.busy():
        raise HTTPException(409, "calibration is running: stop it first")
    try:
        await hub.spooler.start(job, hub.program(job), line)
    except StartRefused as e:
        raise HTTPException(409, str(e))
    except NotConnected as e:
        raise HTTPException(503, str(e))


@app.delete("/api/jobs/{jid}")
async def delete_job(jid: str):
    job = _job(jid)
    if job["state"] in ("printing", "paused"):
        raise HTTPException(409, "the job is printing")
    hub.store.delete(job)
    hub.programs.pop(jid, None)
    hub.autosaves.delete(jid)
    await hub.broadcast_kind("jobs")
    return {"ok": True}


# ===================================================================== autosaves (the editor's unsaved work)
@app.get("/api/autosave")
async def list_autosaves():
    return hub.autosaves.listing()


@app.get("/api/autosave/{key}")
async def get_autosave(key: str):
    try:
        a = hub.autosaves.get(key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return a                                     # null: nothing autosaved (not an error: it's asked on every open)


@app.put("/api/autosave/{key}")
async def put_autosave(key: str, body: dict = Body(...)):
    try:
        fresh = hub.autosaves.get(key) is None
        out = hub.autosaves.put(key, body)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if fresh:                                    # other screens list it (not on every keystroke after that)
        await hub.broadcast({"type": "autosaves"})
    return out


@app.delete("/api/autosave/{key}")
async def delete_autosave(key: str):
    try:
        hub.autosaves.delete(key)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await hub.broadcast({"type": "autosaves"})
    return {"ok": True}


# ===================================================================== web client
if STATIC.exists():
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="web")
else:
    @app.get("/", response_class=HTMLResponse)
    async def no_web():
        return "<p>The web client isn't built yet: <code>cd web && npm install && npm run build</code></p>"
