"""The network printer: phones and computers print to "Polar Plot" with no driver (IPP Everywhere,
AirPrint, Mopria), and every printed page becomes a draft job. Nothing ever starts by itself.

CUPS's ippeveprinter does the protocol and the network announcement; it runs print_job.py for each
job, which hands the document to the hub's /api/print. This module writes its printer description
(paper sizes that fit the board, margins, formats) and keeps it running.
"""
import asyncio
import logging
import os
import shutil
import signal
from pathlib import Path

log = logging.getLogger("hub.printer")
HERE = Path(__file__).parent
JOB_SCRIPT = HERE / "print_job.py"
ICON = HERE / "printer-icon.png"

# portrait sizes in mm, IPP name: offered when they fit on the board
MEDIA = [("iso_a5_148x210mm", 148, 210), ("iso_a4_210x297mm", 210, 297), ("na_letter_8.5x11in", 215.9, 279.4),
         ("iso_a3_297x420mm", 297, 420), ("iso_a2_420x594mm", 420, 594), ("iso_a1_594x841mm", 594, 841),
         ("iso_a0_841x1189mm", 841, 1189)]


def _col(name, w, h, margin, key=True):
    m = int(margin * 100)
    return ("{" + (f'MEMBER keyword media-key "{name}" ' if key else "") +
            f"MEMBER collection media-size {{ MEMBER integer x-dimension {int(w * 100)} "
            f"MEMBER integer y-dimension {int(h * 100)} }} MEMBER keyword media-size-name {name} "
            f"MEMBER integer media-bottom-margin {m} MEMBER integer media-left-margin {m} "
            f"MEMBER integer media-right-margin {m} MEMBER integer media-top-margin {m} "
            f"MEMBER keyword media-source main MEMBER keyword media-type stationery }}")


def describe(board, margin, ready=None):
    """ippeveprinter attributes file (ipptool syntax) for this board."""
    bw, bh = board["w"], board["h"]
    fits = [(n, w, h) for n, w, h in MEDIA if (w <= bw and h <= bh) or (h <= bw and w <= bh)]
    if not fits:
        fits = MEDIA[:1]
    names = [n for n, _, _ in fits]
    default = "iso_a4_210x297mm" if "iso_a4_210x297mm" in names else names[0]
    ready = [n for n in (ready or [default]) if n in names] or [default]
    dims = {n: (w, h) for n, w, h in fits}
    custom_max = f"custom_max_{int(min(bw, bh))}x{int(max(bw, bh))}mm"
    lines = [
        "ATTR boolean color-supported false",
        "ATTR integer copies-default 1",
        "ATTR rangeOfInteger copies-supported 1-1",
        "ATTR keyword finishings-col-supported finishing-template",
        "ATTR collection finishings-col-database { MEMBER keyword finishing-template none }",
        "ATTR collection finishings-col-default { MEMBER keyword finishing-template none }",
        "ATTR collection finishings-col-ready { MEMBER keyword finishing-template none }",
        "ATTR enum finishings-default 3",
        "ATTR enum finishings-ready 3",
        "ATTR enum finishings-supported 3",
        f"ATTR keyword media-supported {','.join(names + ['custom_min_50x50mm', custom_max])}",
        f"ATTR keyword media-default {default}",
        f"ATTR keyword media-ready {','.join(ready)}",
        "ATTR collection media-col-database " + ",".join(_col(n, w, h, margin, key=False) for n, w, h in fits),
        f"ATTR collection media-col-default {_col(default, *dims[default], margin)}",
        "ATTR collection media-col-ready " + ",".join(_col(n, *dims[n], margin) for n in ready),
        "ATTR collection media-size-supported " + ",".join(
            f"{{ MEMBER integer x-dimension {int(w * 100)} MEMBER integer y-dimension {int(h * 100)} }}"
            for _, w, h in fits),
        f"ATTR integer media-bottom-margin-supported {int(margin * 100)}",
        f"ATTR integer media-left-margin-supported {int(margin * 100)}",
        f"ATTR integer media-right-margin-supported {int(margin * 100)}",
        f"ATTR integer media-top-margin-supported {int(margin * 100)}",
        "ATTR keyword media-source-supported main",
        "ATTR keyword media-type-supported stationery",
        "ATTR keyword media-col-supported media-bottom-margin,media-left-margin,media-right-margin,"
        "media-size,media-size-name,media-source,media-top-margin,media-type",
        "ATTR enum orientation-requested-default 3",
        "ATTR enum orientation-requested-supported 3,4,5,6",
        "ATTR keyword output-bin-default face-up",
        "ATTR keyword output-bin-supported face-up",
        "ATTR boolean page-ranges-supported true",
        "ATTR integer pages-per-minute 1",
        "ATTR keyword print-color-mode-default monochrome",
        "ATTR keyword print-color-mode-supported monochrome",
        "ATTR keyword print-content-optimize-default auto",
        "ATTR keyword print-content-optimize-supported auto,graphic,photo,text,text-and-graphic",
        "ATTR enum print-quality-default 4",
        "ATTR enum print-quality-supported 3,4,5",
        "ATTR keyword print-rendering-intent-default auto",
        "ATTR keyword print-rendering-intent-supported auto",
        "ATTR resolution printer-resolution-default 300dpi",
        "ATTR resolution printer-resolution-supported 300dpi",
        "ATTR resolution pwg-raster-document-resolution-supported 300dpi",
        "ATTR keyword pwg-raster-document-type-supported black_1,sgray_8",
        "ATTR keyword pwg-raster-document-sheet-back normal",
        "ATTR keyword urf-supported CP1,IS1,MT1,OB10,PQ3-4-5,RS300,V1.4,W8",
        "ATTR keyword sides-default one-sided",
        "ATTR keyword sides-supported one-sided",
        'ATTR textWithoutLanguage printer-make-and-model "Polar Plot wall plotter"',
        'ATTR textWithoutLanguage printer-device-id "MFG:Polar Plot;MDL:Wall plotter;CMD:PDF,PWG,URF,JPEG,PNG;"',
        "ATTR mimeMediaType document-format-supported application/pdf,image/pwg-raster,image/urf,image/jpeg,"
        "image/png,application/octet-stream",
    ]
    return "\n".join(lines) + "\n"


class PrinterService:
    def __init__(self, hub):
        self.hub = hub
        self.proc = None
        self.task = None
        self.state = "off"           # off / running / unavailable / failed
        self.error = ""

    def info(self):
        s = self.hub.settings["printer"]
        return {"state": self.state, "error": self.error, "name": s["name"], "port": s["port"]}

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._supervise())

    async def restart(self):
        await self.stop()
        self.start()

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        await self._kill()
        self.state = "off"

    async def _kill(self):
        if self.proc and self.proc.returncode is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()
        self.proc = None

    async def _supervise(self):
        try:
            while True:
                s = self.hub.settings["printer"]
                if not s.get("enabled"):
                    self.state, self.error = "off", ""
                    return
                exe = shutil.which("ippeveprinter") or ("/usr/sbin/ippeveprinter" if os.path.exists("/usr/sbin/ippeveprinter") else None)
                if not exe:
                    self.state = "unavailable"
                    self.error = "ippeveprinter isn't installed (sudo apt install cups-ipp-utils)"
                    log.warning(self.error)
                    return
                if not os.access(JOB_SCRIPT, os.X_OK):      # e.g. a checkout that lost the executable bit
                    JOB_SCRIPT.chmod(JOB_SCRIPT.stat().st_mode | 0o111)
                d = self.hub.data / "printer"
                (d / "spool").mkdir(parents=True, exist_ok=True)
                conf = d / "printer.conf"
                conf.write_text(describe(self.hub.settings["board"], float(s.get("margin", 10.0)),
                                         self._ready_media()))
                args = [exe, "-p", str(int(s["port"])), "-a", str(conf), "-c", str(JOB_SCRIPT), "-d", str(d / "spool"),
                        "-r", "_print,_universal", "--no-web-forms"]   # (-M/-m/-s clash with -a: they're in the file)
                if os.environ.get("POLARPLOT_PRINTER_DNSSD") == "off":   # a test hub: don't announce it
                    args[args.index("_print,_universal")] = "off"
                if ICON.exists():
                    args += ["-i", str(ICON)]
                args.append(s["name"])
                env = dict(os.environ, POLARPLOT_HUB=f"http://127.0.0.1:{self.hub.settings['http']['port']}")
                self.proc = await asyncio.create_subprocess_exec(
                    *args, env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                self.state, self.error = "running", ""
                await self._tell()
                log.info("network printer %r on port %s", s["name"], s["port"])
                tail = []
                async for raw in self.proc.stderr:
                    line = raw.decode(errors="replace").rstrip()
                    if line and "Avahi state" not in line:
                        tail = (tail + [line])[-5:]
                        log.debug("ippeveprinter: %s", line)
                code = await self.proc.wait()
                self.state = "failed"
                self.error = (tail[-1] if tail else "") or f"ippeveprinter exited ({code})"
                log.warning("network printer stopped: %s; restarting in 10 s", self.error)
                await self._tell()
                await asyncio.sleep(10)
        except asyncio.CancelledError:
            await self._kill()
            raise

    async def _tell(self):
        try:
            await self.hub.broadcast(self.hub.status_msg())
        except Exception:  # noqa
            pass

    def _ready_media(self):
        """The paper on the board now is what the printer says is loaded (phones pick it by default)."""
        p = self.hub.settings["paper"]
        w, h = sorted((p["w"], p["h"]))
        for n, mw, mh in MEDIA:
            if abs(mw - w) < 2 and abs(mh - h) < 2:
                return [n]
        return None
