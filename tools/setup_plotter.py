#!/usr/bin/env python3
"""Set up a freshly wired plotter over USB, step by step. From the project folder:

    uv run --group flash tools/setup_plotter.py [--micropython ESP32_GENERIC_C3-....bin]

With the board on USB (the buck's wire off its 5V pin: see firmware/README.md) and the 12 V supply on:

  1. MicroPython: checks the board runs it, or puts it on with esptool (--micropython FILE).
  2. Drivers: both TMC2209s answer on the UART with no faults (firmware/bringup.py). Nothing moves.
  3. Motors: if you say yes, each turns a quarter turn out and back, slowly, at 250 mA.
  4. Wi-Fi: asks for your network and writes firmware/wifi_secrets.py (gitignored, only you can read
     it). The board joins it over USB, sends a packet to this computer and takes a connection from it,
     the two ways the hub and the plotter talk (firmware/linktest.py). HUB is set to this computer.
  5. Update key: makes firmware/fw_key.py if the hub hasn't yet, copies it to the board over USB (it
     never goes over the network or appears on screen) and checks the board has the same key.
  6. Installs the firmware, restarts it and waits for it to say it's ready on Wi-Fi.
  7. Hub: if a hub is running here, points it at the plotter and waits for it to connect.

Run it again at any time: it keeps the board's saved settings (pen position, calibration, servo).
Over-the-air updates from the hub take over once it's installed.
"""
import argparse
import ast
import getpass
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
sys.path.insert(0, str(ROOT))
from hub.firmware import KEY_FILE, ensure_key  # noqa: E402

INSTALL = ("agent.py", "server.py", "homing.py", "fwsafe.py", "boot.py", "main.py", "wifi_secrets.py", KEY_FILE)
ANNOUNCE_PORT = 2324
ESPRESSIF_USB = 0x303A           # the C3's own USB; then common USB-serial chips (CP210x, CH340, FTDI)
USB_SERIAL = (ESPRESSIF_USB, 0x10C4, 0x1A86, 0x0403)
WIFI_STATUS = {201: "no network of that name was found", 202: "the password was refused",
               203: "the router didn't finish connecting", 204: "the handshake failed"}


def step(n, text):
    print(f"\n\033[1m{n}. {text}\033[0m")


def fail(text):
    print(f"\n\033[31m{text}\033[0m")
    sys.exit(1)


def ask(prompt, default=None, yes=False):
    if yes and default is not None:
        return default
    a = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return a or (default or "")


def confirm(prompt, yes=False):
    return yes or input(f"{prompt} [Y/n]: ").strip().lower() in ("", "y", "yes")


class Board:
    def __init__(self, port):
        self.port = port

    def mpremote(self, *args, mount=False, echo=True, check=True):
        """Run mpremote on the board; returns its output lines. With mount, the board sees the local
        firmware folder as its current directory, so it runs files from there without installing them."""
        cmd = [sys.executable, "-m", "mpremote", "connect", self.port]
        if mount:
            cmd += ["mount", str(FW)]
        p = subprocess.Popen(cmd + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        lines = []
        for line in p.stdout:
            line = line.rstrip("\n")
            lines.append(line)
            if echo and not line.startswith(("Local directory", "LINK:", "KEY ")):
                print("   ", line)
        if p.wait() and check:
            fail("mpremote failed (above). Is the board plugged in, and nothing else using its port?")
        return lines

    def exec(self, code, **kw):
        return self.mpremote("exec", code, **kw)


def find_port():
    from serial.tools import list_ports
    ports = [p for p in list_ports.comports() if p.vid in USB_SERIAL]
    ports.sort(key=lambda p: p.vid != ESPRESSIF_USB)
    if not ports:
        fail("No ESP32 found on USB. Plug it in (a data cable, not a charge-only one), or give --port.")
    if len(ports) > 1 and ports[0].vid == ports[1].vid:
        fail("More than one possible board: give --port (one of %s)." % ", ".join(p.device for p in ports))
    return ports[0].device


def flash_micropython(port, image):
    for args in (["erase-flash"], ["--baud", "460800", "write-flash", "0", str(image)]):
        if subprocess.run([sys.executable, "-m", "esptool", "--chip", "esp32c3", "--port", port] + args).returncode:
            fail("esptool failed. Hold the board's BOOT button while you plug it in, then run this again.")
    time.sleep(3)                                   # the board restarts and its USB port comes back


def read_secrets():
    """The settings in an existing wifi_secrets.py, read as data (never run)."""
    out = {}
    try:
        for node in ast.parse((FW / "wifi_secrets.py").read_text()).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                out[node.targets[0].id] = node.value.value
    except (OSError, SyntaxError, AttributeError):
        pass
    return out


def write_secrets(s):
    path = FW / "wifi_secrets.py"
    text = ("# wifi_secrets.py - your Wi-Fi details, written by tools/setup_plotter.py. Never commit it.\n"
            + "".join(f"{k} = {s[k]!r}\n" for k in ("SSID", "PASSWORD", "HOSTNAME", "HUB")))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)


def my_ip(towards="192.0.2.1"):
    """This computer's address on the route to `towards` (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((towards, 9))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def link_test(board, hub_ip):
    """The board joins Wi-Fi over USB, then sends a UDP packet here (as its boot announcement will reach
    the hub) and takes a TCP connection from here on port 2323 (as the hub will make).
    Returns (board ip, this computer's ip, udp ok, udp was on the hub's own port, tcp ok)."""
    # join first, to learn the board's address (mpremote's output arrives when it ends)
    lines = board.exec("import linktest; linktest.wifi()", mount=True, echo=False, check=False)
    ip = next((m.group(1) for m in (re.match(r"LINK: ip (\S+)", x) for x in lines) if m), None)
    if not ip:
        code = next((m.group(1) for m in (re.match(r"LINK: wifi failed (\d+)", x) for x in lines) if m), None)
        if code:
            fail("The board couldn't join the Wi-Fi: %s (status %s). It needs a 2.4 GHz network."
                 % (WIFI_STATUS.get(int(code), "unknown"), code))
        fail("The Wi-Fi test didn't run:\n    " + "\n    ".join(lines))
    print(f"    joined, with address {ip}")
    here = my_ip(ip) or hub_ip
    if here != hub_ip:
        print(f"    (this computer reaches it from {here}, not {hub_ip}: using {here})")
        hub_ip = here
    token = secrets.token_hex(8)
    tcp = {"ok": False}

    def connect():
        end = time.time() + 40
        while time.time() < end and not tcp["ok"]:
            try:
                with socket.create_connection((ip, 2323), timeout=2) as c:
                    c.sendall((token + "\n").encode())
                    c.settimeout(5)
                    tcp["ok"] = c.recv(16).startswith(b"ok")
                    return
            except OSError:
                time.sleep(0.5)

    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        udp.bind(("0.0.0.0", ANNOUNCE_PORT))
        port, real = ANNOUNCE_PORT, True
    except OSError:
        udp.bind(("0.0.0.0", 0))
        port, real = udp.getsockname()[1], False
    udp.settimeout(1)
    got = {"udp": False}

    def listen():
        end = time.time() + 45
        while time.time() < end and not got["udp"]:
            try:
                data, _ = udp.recvfrom(256)
            except OSError:
                continue
            got["udp"] = data.decode(errors="replace").strip() == "polarplot-setup " + token

    threads = [threading.Thread(target=listen, daemon=True), threading.Thread(target=connect, daemon=True)]
    for th in threads:
        th.start()
    board.exec(f"import linktest; linktest.run({hub_ip!r}, {port}, {token!r})", mount=True, echo=False, check=False)
    for th in threads:
        th.join(timeout=5)
    udp.close()
    return ip, hub_ip, got["udp"], real, tcp["ok"]


def watch_start(port, timeout=90):
    """Restart the board's MicroPython (a soft reset keeps the USB port) and show what it prints until
    the server says it's ready. Returns (ip, firmware version) or None."""
    import serial
    with serial.Serial(port, 115200, timeout=0.5) as s:
        s.write(b"\r\x03\x03\x02")                  # stop whatever runs, friendly REPL
        time.sleep(0.3)
        s.reset_input_buffer()
        s.write(b"\x04")                            # soft reset: boot.py, then main.py
        buf, end = b"", time.time() + timeout
        while time.time() < end:
            buf += s.read(256)
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.decode(errors="replace").rstrip()
                if line:
                    print("   ", line)
                m = re.search(r"READY: G-code server on (\S+) port \d+, firmware (\w+)", line)
                if m:
                    return m.group(1), m.group(2)
    return None


def servo_setup(ip, gpio):
    """A fresh board has no pen lift set up, and the hub's Control tab only tunes one that exists. Start
    it centred, with up = down, so nothing slams; tune the real up and down in Control."""
    try:
        with socket.create_connection((ip, 2323), timeout=5) as c:
            f = c.makefile("rw", newline="\n")
            f.write("SERVO\n")
            f.flush()
            if f.readline().strip() != "ok no servo":
                return
            f.write(f"SERVO {gpio} 1500 1500\n")
            f.flush()
            ok = f.readline().startswith("ok")
    except OSError:
        ok = False
    print(f"    pen lift: servo on GPIO {gpio}, centred; tune it in the hub's Control tab" if ok
          else "    couldn't set up the pen lift: send SERVO 9 1500 1500 to the plotter later")


def hub_api(url, path, data=None, method=None):
    req = urllib.request.Request(url + path, method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"null")


def main():
    ap = argparse.ArgumentParser(description="Set up a freshly wired plotter over USB, step by step.")
    ap.add_argument("--port", help="the board's serial port (found by itself if there's one board)")
    ap.add_argument("--micropython", type=Path, metavar="FILE.bin",
                    help="flash this MicroPython build first (erases the board)")
    ap.add_argument("--no-motors", action="store_true", help="don't turn the motors")
    ap.add_argument("--hub-ip", help="the hub computer's address, if the hub won't run on this computer")
    ap.add_argument("--hub", default="http://localhost:8080", help="the running hub, to point at the plotter")
    ap.add_argument("--servo-gpio", type=int, default=9, help="the pen servo's GPIO (default 9)")
    ap.add_argument("--yes", "-y", action="store_true", help="take the defaults; don't ask")
    a = ap.parse_args()

    port = a.port or find_port()
    board = Board(port)
    print(f"Board on {port}.")

    step(1, "MicroPython")
    if a.micropython:
        if not confirm(f"Erase the board and flash {a.micropython.name}?", a.yes):
            sys.exit(0)
        flash_micropython(port, a.micropython)
    out = board.exec("import sys; print('MPY', sys.implementation.name, sys.implementation.version[:3], sys.platform)",
                     echo=False, check=False)
    m = next((x for x in out if x.startswith("MPY micropython")), None)
    if not m:
        fail("The board isn't running MicroPython. Download the ESP32-C3 build from\n"
             "https://micropython.org/download/ESP32_GENERIC_C3/ and run this again with --micropython FILE.bin")
    print("   ", m[4:])

    step(2, "Drivers (nothing moves)")
    out = board.exec("import bringup; bringup.run(False)", mount=True)
    if "BRINGUP: drivers ok" not in out:
        fail("Fix the drivers first (above), then run this again.")

    step(3, "Motors: a quarter turn each, slowly, at low current")
    if a.no_motors:
        print("    skipped (--no-motors)")
    elif confirm("Belts off the pulleys (or the gondola resting on something)? Turn each motor now?", a.yes):
        board.exec("import bringup; bringup.run()", mount=True)
        if not confirm("Did both motors turn as it described? (If not, change agent.py as it says, then "
                       "run this again.) Carry on?", a.yes):
            sys.exit(0)

    step(4, "Wi-Fi, and the link to the hub")
    old = read_secrets()
    s = dict(old)
    s["SSID"] = ask("Wi-Fi network name (2.4 GHz)", old.get("SSID") or None, a.yes and bool(old.get("SSID")))
    if not s["SSID"]:
        fail("The plotter needs a Wi-Fi network.")
    if a.yes and old.get("PASSWORD") is not None:
        s["PASSWORD"] = old["PASSWORD"]
    else:
        pw = getpass.getpass("Wi-Fi password" + (" [keep the saved one]" if old.get("PASSWORD") else "") + ": ")
        s["PASSWORD"] = pw or old.get("PASSWORD", "")
    s["HOSTNAME"] = ask("The plotter's name on the network", old.get("HOSTNAME") or "plotter", a.yes)
    hub_ip = a.hub_ip or old.get("HUB") or my_ip() or ""
    s["HUB"] = hub_ip
    write_secrets(s)                                 # read by the board over USB, through mpremote's mount
    ip, hub_ip, udp_ok, real_port, tcp_ok = link_test(board, hub_ip)
    if s["HUB"] != hub_ip and not a.hub_ip:
        s["HUB"] = hub_ip
        write_secrets(s)
    print(f"    plotter -> this computer ({hub_ip}), UDP {'port 2324' if real_port else '(the hub has 2324)'}: "
          + ("ok" if udp_ok else "NOT RECEIVED"))
    print(f"    this computer -> plotter ({ip}), TCP port 2323: " + ("ok" if tcp_ok else "NO CONNECTION"))
    if not udp_ok:
        print("    The hub won't hear the plotter announce itself: this computer's firewall may block UDP 2324\n"
              "    (sudo ufw allow 2324/udp), or the two are on networks that don't route to each other.\n"
              "    It still works if you put the plotter's address in the hub's Settings.")
    if not tcp_ok:
        fail("This computer can't connect to the plotter. Are they on the same network? Some routers keep\n"
             "Wi-Fi devices apart (\"client isolation\" or a guest network): turn that off for the plotter.")

    step(5, "Firmware-update key (over USB only)")
    key = ensure_key(FW)
    print(f"    {FW / KEY_FILE} (only your user can read it)")
    board.mpremote("cp", str(FW / KEY_FILE), ":" + KEY_FILE, echo=False)
    import hashlib
    want = hashlib.sha256(key.encode()).hexdigest()[:16]
    out = board.exec("import fw_key, hashlib, binascii; "
                     "print('KEY', binascii.hexlify(hashlib.sha256(fw_key.FW_KEY.encode()).digest()).decode()[:16])",
                     echo=False, check=False)
    if not any(x.strip() == "KEY " + want for x in out):
        fail("The key on the board doesn't match. Run this again.")
    print("    copied, and the board's key matches this computer's")

    step(6, "Install the firmware and start it")
    print("    " + ", ".join(INSTALL))
    # a fresh install: drop precompiled copies and any half-finished over-the-air update, keep saved settings
    board.exec("import os\nfor f in os.listdir():\n"
               "    if f.endswith(('.mpy', '.bak', '.new')) or f == 'fw_pending.json':\n        os.remove(f)",
               echo=False)
    board.mpremote("cp", *[str(FW / f) for f in INSTALL], ":", echo=False)
    print("    Starting it. The motors switch on and hold at full current from here on.")
    ready = watch_start(port)
    if not ready:
        fail("It didn't say it was ready within 90 s (its output is above).")
    ip, fw = ready
    print(f"    ready at {ip}, firmware {fw}")
    servo_setup(ip, a.servo_gpio)

    step(7, "Hub")
    try:
        st = hub_api(a.hub, "/api/state")
    except OSError:
        print(f"    No hub at {a.hub}. Start it (README: Installing the hub); the plotter announces itself to\n"
              f"    {hub_ip} every 30 s, so the hub finds it within half a minute.")
    else:
        if st.get("address", "").split(":")[0] != ip:
            hub_api(a.hub, "/api/settings", {"plotter": {"host": ip, "port": 2323}}, "PUT")
            print(f"    pointed the hub at {ip}")
        end = time.time() + 30
        while time.time() < end and not hub_api(a.hub, "/api/state").get("connected"):
            time.sleep(1)
        print("    the hub is connected to the plotter" if hub_api(a.hub, "/api/state").get("connected")
              else "    the hub hasn't connected yet: look at its Settings tab")

    print("\n\033[1mDone.\033[0m Unplug the USB cable, switch the 12 V supply off, put the buck's wire back on the\n"
          "5V pin, and switch on. From now on, update the firmware from the hub (Settings > Plotter firmware).\n"
          "Next: the hub's Control tab, to tell it where the pen is (README: Point it at the plotter).")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        sys.exit(130)
