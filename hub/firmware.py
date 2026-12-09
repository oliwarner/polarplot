"""Over-the-air firmware updates for the plotter, and its boot announcements.

When the plotter says which bytecode its MicroPython loads (STATUS "mpy"), the files are compiled here
with mpy-cross and sent as .mpy: the board then needn't compile ~70 KB of source at every start,
which is the biggest call on its RAM. Otherwise (older firmware, no mpy-cross) the source is sent.

The plotter runs MicroPython; its own code is a few Python files. Updating means sending those files
(chunked, with a SHA-256 each, and the shared key), committing, and waiting for the plotter to come
back running them. If the new code doesn't come up, the plotter rolls itself back (fwsafe.py), so a
bad update costs a minute, not a trip with a USB cable.
"""
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import time
from pathlib import Path

log = logging.getLogger("hub.firmware")

KEY_FILE = "fw_key.py"        # made on first run, gitignored, copied to the board: see key_dir


def key_dir(fw_dir):
    """Where this computer keeps the plotter's secrets (fw_key.py, and wifi_secrets.py from the USB setup):
    the firmware folder itself in a project checkout, or, when that's read-only (the .deb puts it in
    /opt/polarplot), ~/.local/share/polarplot/firmware."""
    import os
    from .config import DATA_DIR
    fw_dir = Path(fw_dir)
    if os.access(fw_dir, os.W_OK) and not (fw_dir.parent / ".packaged").exists():   # (root can write /opt)
        return fw_dir
    return DATA_DIR / "firmware"


def key_path(fw_dir):
    return key_dir(fw_dir) / KEY_FILE


def read_key(fw_dir):
    """FW_KEY from fw_key.py (in key_dir(fw_dir)), or None."""
    import re
    try:
        m = re.search(r'^FW_KEY\s*=\s*["\']([^"\']+)["\']', key_path(fw_dir).read_text(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def _key_file_text(key):
    return ("# fw_key.py - this plotter's firmware-update key. Made by the hub on its first run; never\n"
            "# commit it. Copy it to the board with the other files (mpremote cp fw_key.py :).\n"
            "# Anyone with this key who can reach the plotter can replace its firmware.\n"
            f'FW_KEY = "{key}"\n')


def ensure_key(fw_dir, legacy=None):
    """The firmware-update key, made the first time it's needed. It lives in fw_key.py (see key_dir), a tiny
    module the board imports and the hub reads, so the two can't disagree. `legacy` is a key from
    before (the hub's old firmware.key setting), kept so a board that already has it still updates."""
    import os
    import secrets
    key = read_key(fw_dir)
    if key:
        return key
    key = legacy or secrets.token_hex(16)
    path = key_path(fw_dir)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(_key_file_text(key))
    os.chmod(path, 0o600)
    log.info("made a new firmware-update key in %s", path)
    return key

MODULES = ("agent", "server", "homing")   # sent over the air; boot.py, fwsafe.py and main.py are USB-only
FILES = tuple(m + ".py" for m in MODULES)  # their sources
CHUNK = 768                             # bytes per FWDATA line (about 1 KB of base64)


def mpy_cross():
    """mpy-cross's path and the bytecode version it emits ([6, 3]), or None."""
    import re
    import shutil
    import subprocess
    import sys
    exe = Path(sys.executable).with_name("mpy-cross")
    exe = str(exe) if exe.exists() else shutil.which("mpy-cross")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"mpy v(\d+)\.(\d+)", out)
    return (exe, [int(m.group(1)), int(m.group(2))]) if m else None


def can_precompile(status):
    """Whether this plotter loads what our mpy-cross makes: the same bytecode version, and a sub-version
    no newer than its own. The plotter says (STATUS "mpy") from firmware 2026-12-02 on."""
    dev = (status or {}).get("mpy")
    mc = mpy_cross()
    return bool(dev and mc and mc[1][0] == dev[0] and mc[1][1] <= dev[1])


def local_files(fw_dir, mpy=False):
    """{file name: bytes} as they'd be sent, in MODULES order: the sources, or compiled to .mpy."""
    if not mpy:
        return {name: (Path(fw_dir) / name).read_bytes() for name in FILES}
    import subprocess
    import tempfile
    exe = mpy_cross()[0]
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for m in MODULES:
            dest = Path(tmp) / (m + ".mpy")
            # compiled from inside the folder, so the file name it keeps (for tracebacks) is just "agent.py"
            r = subprocess.run([exe, "-o", str(dest), m + ".py"], cwd=fw_dir, capture_output=True, text=True, timeout=60)
            if r.returncode:
                raise RuntimeError(f"mpy-cross couldn't compile {m}.py: {r.stderr.strip() or r.stdout.strip()}")
            out[m + ".mpy"] = dest.read_bytes()
    return out


def version_of(files):
    """Same hash the firmware computes over its own files (server.fw_version): each file's name and bytes."""
    h = hashlib.sha256()
    for name, data in files.items():
        h.update(name.encode() + b"\n" + data)
    return binascii.hexlify(h.digest()).decode()[:12]


def local_version(fw_dir, mpy=False):
    try:
        return version_of(local_files(fw_dir, mpy))
    except (OSError, RuntimeError):
        return None


class Updater:
    def __init__(self, hub):
        self.hub = hub
        self.task = None
        self.state = {"stage": "idle", "pct": 0, "error": "", "finished": None}

    def busy(self):
        return self.task is not None and not self.task.done()

    async def _progress(self, stage, pct, error=""):
        self.state = {"stage": stage, "pct": round(pct), "error": error,
                      "finished": time.time() if stage in ("done", "failed") else None}
        await self.hub.broadcast({"type": "firmware", **self.state})

    def start(self):
        if self.busy():
            raise RuntimeError("an update is already running")
        if self.hub.spooler.busy():
            raise RuntimeError("a job is printing")
        if not self.hub.link.connected:
            raise RuntimeError("the plotter is not connected")
        if not read_key(self.hub.settings["firmware"]["dir"]):
            raise RuntimeError(f"no firmware key: {key_path(self.hub.settings['firmware']['dir'])} is missing (restart the hub to make one)")
        self.task = asyncio.create_task(self._run())

    async def _ask(self, line):
        r = await self.hub.link.command(line, timeout=30)
        if not r.startswith("ok"):
            raise RuntimeError(r.removeprefix("error: "))
        return r

    async def _run(self):
        hub = self.hub
        cfg = hub.settings["firmware"]
        key = read_key(cfg["dir"])
        try:
            mpy = cfg.get("precompile", True) and can_precompile(hub.link.status)
            running = (hub.link.status or {}).get("fw_files") or []
            if not mpy and any(f.endswith(".mpy") for f in running) and cfg.get("precompile", True):
                # back from .mpy to source can't be rolled back cleanly (fwsafe can't delete a file that
                # wasn't there before), so only on purpose: settings firmware.precompile = false
                raise RuntimeError("the plotter runs precompiled firmware but it can't be compiled here "
                                   "(is mpy-cross installed, and does it match the plotter's MicroPython?)")
            files = local_files(cfg["dir"], mpy)
            if mpy:
                await hub.log("firmware: sending it precompiled (.mpy)")
            target = version_of(files)
            total = sum(len(b) for b in files.values())
            sent = 0
            await self._progress("uploading", 0)
            for name, data in files.items():
                sha = hashlib.sha256(data).hexdigest()
                await self._ask(f"FWBEGIN {key} {name} {len(data)} {sha}")
                for i in range(0, len(data), CHUNK):
                    await self._ask("FWDATA " + base64.b64encode(data[i:i + CHUNK]).decode())
                    sent += len(data[i:i + CHUNK])
                    if i % (CHUNK * 8) == 0:
                        await self._progress("uploading", 90 * sent / total)
                await self._ask("FWEND")
            hub.expect_reboot = True                    # we're restarting it: the pen hasn't moved
            await self._ask(f"FWCOMMIT {key}")
            await self._progress("restarting", 92)
            t_end = time.time() + 150                   # rollback can take up to ~2 boots + 90 s
            seen_down = False
            while time.time() < t_end:
                await asyncio.sleep(1)
                st = hub.link.status if hub.link.connected else None
                if not hub.link.connected:
                    seen_down = True
                elif seen_down and st and st.get("fw"):
                    if st["fw"] == target:
                        await self._progress("done", 100)
                        await hub.log(f"firmware updated to {target}")
                        return
                    await self._progress("failed", 100, f"the plotter came back with {st['fw']}, not {target}: "
                                                         "it rolled the update back")
                    return
            await self._progress("failed", 100, "the plotter didn't come back within 150 s")
        except Exception as e:  # noqa
            log.warning("firmware update failed: %s", e)
            try:
                await hub.link.command("FWABORT", timeout=5)
            except Exception:  # noqa
                pass
            await self._progress("failed", 100, str(e))
        finally:
            hub.expect_reboot = False             # from now on, a restart is unexpected again


class AnnounceProtocol(asyncio.DatagramProtocol):
    """Receives the plotter's "I'm here" broadcasts."""

    def __init__(self, hub):
        self.hub = hub

    def datagram_received(self, data, addr):
        try:
            msg = json.loads(data.decode())
        except ValueError:
            return
        if msg.get("polarplot") == 1 or msg.get("wallplot") == 1:   # "wallplot": firmware before the rename
            asyncio.ensure_future(self.hub.on_announce(msg, addr[0]))


def rotate(fw_dir, hub_url="http://localhost:8080"):
    """Change the key without a cable: send the board a new fw_key.py as an update signed with the old
    key, wait for it to restart, then switch the local file over. Standard library only."""
    import os
    import secrets
    import urllib.request

    def ask(line):
        req = urllib.request.Request(hub_url + "/api/plotter/command", json.dumps({"line": line}).encode(),
                                     {"Content-Type": "application/json"})
        reply = json.load(urllib.request.urlopen(req, timeout=30))["reply"]
        if not reply.startswith("ok"):
            raise SystemExit(f"the plotter said: {reply}")
        return reply

    old = read_key(fw_dir)
    if not old:
        raise SystemExit(f"no {KEY_FILE} yet: there's nothing to rotate (run without 'rotate' to make one)")
    new = secrets.token_hex(16)
    text = _key_file_text(new)
    data = text.encode()
    ask(f"FWBEGIN {old} {KEY_FILE} {len(data)} {hashlib.sha256(data).hexdigest()}")
    ask("FWDATA " + base64.b64encode(data).decode())
    ask("FWEND")
    ask(f"FWCOMMIT {old}")
    print("sent; waiting for the plotter to restart with it ...")
    time.sleep(10)
    for _ in range(60):
        try:
            ask("STATUS")
            break
        except (OSError, SystemExit):
            time.sleep(2)
    else:
        raise SystemExit(f"the plotter hasn't come back: {KEY_FILE} here is unchanged (it may have rolled back)")
    path = key_path(fw_dir)
    path.write_text(text)
    os.chmod(path, 0o600)
    print(f"new key in {path} and on the plotter")


if __name__ == "__main__":
    # python3 -m hub.firmware            make firmware/fw_key.py if it isn't there yet (for a first USB
    #                                    install before the hub has ever run) and say where it is
    # python3 -m hub.firmware rotate     change the key over Wi-Fi, through the running hub
    #                                    (--hub http://host:8080 if it isn't on this computer)
    # Standard library only.
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m hub.firmware", description="The plotter's firmware-update key.")
    ap.add_argument("action", nargs="?", choices=["make", "rotate"], default="make")
    ap.add_argument("--dir", type=Path, default=Path(__file__).resolve().parents[1] / "firmware")
    ap.add_argument("--hub", default="http://localhost:8080")
    a = ap.parse_args()
    if a.action == "rotate":
        rotate(a.dir, a.hub)
    else:
        ensure_key(a.dir)
        print(f"firmware-update key: {key_path(a.dir)}")
