#!/usr/bin/env python3
"""Set up a freshly wired plotter over USB, step by step. From the project folder:

    uv run --group flash tools/setup_plotter.py        (or, installed from the .deb: polarplot setup)

With the board on USB (the buck's wire off its 5V pin: see firmware/README.md) and the 12 V supply on:

  1. Which board: lists the ESP32s on USB and, if there's more than one, asks which (never guesses).
     Shows its chip and MAC address, refuses anything but an ESP32-C3, and asks before going on. Later
     steps check the MAC again before writing anything, in case the board was swapped.
  2. MicroPython: checks the board runs it, or (after asking, naming the board) erases it and puts on
     the build named in firmware/micropython.json (the .deb carries it; a checkout downloads it once
     and checks its SHA-256). --flash does that even when it runs MicroPython already.
  3. Drivers: both TMC2209s answer on the UART with no faults (firmware/bringup.py). Nothing moves.
  4. Motors: if you say yes, each turns a quarter turn out and back, slowly, at 250 mA.
  5. Wi-Fi: asks for your network and writes wifi_secrets.py beside the update key (firmware/ in a
     checkout, gitignored; ~/.local/share/polarplot/firmware/ when installed), readable only by you.
     The board joins it over USB, sends a packet to this computer and takes a connection from it, the
     two ways the hub and the plotter talk (firmware/linktest.py). HUB is set to this computer.
  6. Update key: makes fw_key.py if the hub hasn't yet, copies it to the board over USB (it never goes
     over the network or appears on screen) and checks the board has the same key.
  7. Installs the firmware, restarts it and waits for it to say it's ready on Wi-Fi.
  8. Hub: if a hub is running here, points it at the plotter and waits for it to connect.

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
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
sys.path.insert(0, str(ROOT))
from hub.config import DATA_DIR  # noqa: E402
from hub.firmware import KEY_FILE, ensure_key, key_dir  # noqa: E402

# this computer's secrets for the plotter: firmware/ in a checkout, the data folder when installed
SECRETS = key_dir(FW)
MICROPYTHON = json.loads((FW / "micropython.json").read_text())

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
            cmd += ["mount", str(mount_dir())]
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

    def running(self):
        """(MicroPython version line, chip, MAC) from the board's MicroPython, or None if it isn't running it."""
        out = self.exec("import sys, machine, binascii; print('MPY', sys.implementation.name, "
                        "sys.implementation.version[:3], sys.platform); print('CHIP', sys.implementation._machine); "
                        "print('MAC', binascii.hexlify(machine.unique_id(), ':').decode())", echo=False, check=False)
        mpy = next((x[4:] for x in out if x.startswith("MPY micropython")), None)
        if not mpy:
            return None
        chip = next((x[5:] for x in out if x.startswith("CHIP ")), "")
        mac = next((x[4:].strip().lower() for x in out if x.startswith("MAC ")), None)
        return mpy, ("ESP32-C3" if "ESP32C3" in chip.replace("-", "").upper() else chip), mac

    def check_same(self, mac):
        """Stop if the board on the port isn't the one we started with (unplugged and another put in)."""
        now = self.running()
        if not now or now[2] != mac:
            fail(f"The board on {self.port} isn't the one this started with (MAC {mac}, now "
                 f"{now[2] if now else 'unknown'}). Nothing more was written. Run this again.")


_staging = None


def mount_dir():
    """The folder the board sees through mpremote's mount: the firmware folder, with wifi_secrets.py
    beside it. When the secrets are kept elsewhere (an installed copy), a private copy of the two."""
    global _staging
    if SECRETS == FW:
        return FW
    if _staging is None:
        _staging = Path(tempfile.mkdtemp(prefix="polarplot-setup-"))      # mode 700
    for f in FW.glob("*.py"):
        shutil.copy(f, _staging / f.name)
    for f in ("wifi_secrets.py", KEY_FILE):
        if (SECRETS / f).exists():
            shutil.copy(SECRETS / f, _staging / f)
    return _staging


def micropython_image():
    """The MicroPython build to flash: the one the .deb carries, or a copy downloaded once (and checked)."""
    import hashlib
    name, want = MICROPYTHON["file"], MICROPYTHON["sha256"]
    for path in (FW / "micropython" / name, DATA_DIR / "micropython" / name):
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == want:
            return path
    print(f"    downloading {MICROPYTHON['url']}")
    try:
        with urllib.request.urlopen(MICROPYTHON["url"], timeout=60) as r:
            data = r.read()
    except OSError as e:
        fail(f"Couldn't download MicroPython ({e}). Download it yourself and run this again with\n"
             f"--micropython FILE.bin")
    if hashlib.sha256(data).hexdigest() != want:
        fail("The MicroPython download doesn't match its checksum. Try again.")
    path = DATA_DIR / "micropython" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def describe(p):
    """A serial port as a person can tell it apart: device, what USB says it is, its serial number."""
    bits = [f"USB {p.vid:04x}:{p.pid:04x}"]
    if p.serial_number:
        bits.append(f"serial {p.serial_number}")
    if p.location:
        bits.append(f"socket {p.location}")
    return f"{p.device}  {p.product or p.description or 'unknown device'}  ({', '.join(bits)})"


def find_port(given=None, yes=False):
    """The board's serial port. With more than one ESP32-like device plugged in, never a guess: it lists
    them and asks which (or, with --yes, stops)."""
    from serial.tools import list_ports
    ports = [p for p in list_ports.comports() if p.vid in USB_SERIAL]
    ports.sort(key=lambda p: (p.vid != ESPRESSIF_USB, p.device))
    if given:
        port = given
        known = next((p for p in list_ports.comports() if p.device == given), None)
        if not known:
            fail(f"There's no serial port {given}. Plugged in: " + (", ".join(p.device for p in ports) or "none"))
        print("    " + describe(known))
    elif not ports:
        fail("No ESP32 found on USB. Plug it in (a data cable, not a charge-only one), or give --port.")
    elif len(ports) == 1:
        port = ports[0].device
        print("    " + describe(ports[0]))
    else:
        print("    More than one board is plugged in:")
        for i, p in enumerate(ports, 1):
            print(f"      {i}. {describe(p)}")
        if yes:
            fail("Say which with --port, or unplug the others.")
        pick = input(f"    Which one is the plotter's? [1-{len(ports)}]: ").strip()
        if not pick.isdigit() or not 1 <= int(pick) <= len(ports):
            fail("No board chosen.")
        port = ports[int(pick) - 1].device
    if not os.access(port, os.R_OK | os.W_OK):
        fail(f"{port} is there but you aren't allowed to use it. Add yourself to its group, then log out and\n"
             f"back in:   sudo usermod -aG dialout $USER")
    return port


def esptool_identity(port):
    """(chip, MAC) as the ESP32's ROM bootloader reports them (esptool read-mac). Resets the board."""
    r = subprocess.run([sys.executable, "-m", "esptool", "--port", port, "read-mac"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    chip = re.search(r"(?:Chip type:|Chip is)\s*(ESP32[-\w]*)", r.stdout)
    mac = re.search(r"\bMAC:\s*([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})", r.stdout)
    if r.returncode or not (chip and mac):
        print("\n".join("    " + x for x in r.stdout.strip().splitlines()[-8:]))
        fail("esptool couldn't talk to the board. Hold its BOOT button while you plug it in, then run this again.")
    time.sleep(2)                                   # it restarts after; let its USB port come back
    return chip.group(1).upper(), mac.group(1).lower()


def flash_micropython(port, image):
    for args in (["erase-flash"], ["--baud", "460800", "write-flash", "0", str(image)]):
        if subprocess.run([sys.executable, "-m", "esptool", "--chip", "esp32c3", "--port", port] + args).returncode:
            fail("esptool failed. Hold the board's BOOT button while you plug it in, then run this again.")
    time.sleep(3)                                   # the board restarts and its USB port comes back


def read_secrets():
    """The settings in an existing wifi_secrets.py, read as data (never run)."""
    out = {}
    try:
        for node in ast.parse((SECRETS / "wifi_secrets.py").read_text()).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                out[node.targets[0].id] = node.value.value
    except (OSError, SyntaxError, AttributeError):
        pass
    return out


def write_secrets(s):
    SECRETS.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = SECRETS / "wifi_secrets.py"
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
    ap.add_argument("--flash", action="store_true",
                    help=f"erase the board and flash MicroPython {MICROPYTHON['version']} even if it runs MicroPython")
    ap.add_argument("--no-motors", action="store_true", help="don't turn the motors")
    ap.add_argument("--hub-ip", help="the hub computer's address, if the hub won't run on this computer")
    ap.add_argument("--hub", default="http://localhost:8080", help="the running hub, to point at the plotter")
    ap.add_argument("--servo-gpio", type=int, default=9, help="the pen servo's GPIO (default 9)")
    ap.add_argument("--yes", "-y", action="store_true", help="take the defaults; don't ask")
    a = ap.parse_args()

    step(1, "Which board")
    port = find_port(a.port, a.yes)
    board = Board(port)
    mp = board.running()
    chip, mac = (mp[1], mp[2]) if mp and mp[2] else esptool_identity(port)
    print(f"    {chip}, MAC {mac}, " + (f"running MicroPython {mp[0]}" if mp else "not running MicroPython"))
    if chip != "ESP32-C3":
        fail(f"This is an {chip}. Polar Plot's firmware is for the ESP32-C3 only: is it the right board?")
    if not confirm("Set up this board as the plotter?", a.yes):
        sys.exit(0)

    step(2, "MicroPython")
    if not mp or a.micropython or a.flash:
        image = a.micropython
        if not mp:
            print("    The board isn't running MicroPython (a new board, or another firmware).")
        if mp:                                   # the ROM's own word on which chip is about to be erased
            chip, rom_mac = esptool_identity(port)
            if rom_mac != mac or chip != "ESP32-C3":
                fail(f"The bootloader reports a different board ({chip}, MAC {rom_mac}). Nothing was erased.")
        if not confirm(f"Erase the {chip} with MAC {mac} and flash MicroPython "
                       f"{image.name if image else MICROPYTHON['version']}?", a.yes):
            sys.exit(0)
        flash_micropython(port, image or micropython_image())
        mp = board.running()
        if not mp:
            fail("The board still isn't running MicroPython. Unplug it, plug it in again and run this again.")
        if mp[2] != mac:
            fail(f"The board that came back has MAC {mp[2]}, not {mac}. Was another one plugged in? Stopping.")
    print("    MicroPython", mp[0])

    step(3, "Drivers (nothing moves)")
    out = board.exec("import bringup; bringup.run(False)", mount=True)
    if "BRINGUP: drivers ok" not in out:
        fail("Fix the drivers first (above), then run this again.")

    step(4, "Motors: a quarter turn each, slowly, at low current")
    if a.no_motors:
        print("    skipped (--no-motors)")
    elif confirm("Belts off the pulleys (or the gondola resting on something)? Turn each motor now?", a.yes):
        board.exec("import bringup; bringup.run()", mount=True)
        if not confirm("Did both motors turn as it described? (If not, change agent.py as it says, then "
                       "run this again.) Carry on?", a.yes):
            sys.exit(0)

    step(5, "Wi-Fi, and the link to the hub")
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

    step(6, "Firmware-update key (over USB only)")
    board.check_same(mac)
    key = ensure_key(FW)
    print(f"    {SECRETS / KEY_FILE} (only your user can read it)")
    board.mpremote("cp", str(SECRETS / KEY_FILE), ":" + KEY_FILE, echo=False)
    import hashlib
    want = hashlib.sha256(key.encode()).hexdigest()[:16]
    out = board.exec("import fw_key, hashlib, binascii; "
                     "print('KEY', binascii.hexlify(hashlib.sha256(fw_key.FW_KEY.encode()).digest()).decode()[:16])",
                     echo=False, check=False)
    if not any(x.strip() == "KEY " + want for x in out):
        fail("The key on the board doesn't match. Run this again.")
    print("    copied, and the board's key matches this computer's")

    step(7, "Install the firmware and start it")
    board.check_same(mac)
    print("    " + ", ".join(INSTALL))
    # a fresh install: drop precompiled copies and any half-finished over-the-air update, keep saved settings
    board.exec("import os\nfor f in os.listdir():\n"
               "    if f.endswith(('.mpy', '.bak', '.new')) or f == 'fw_pending.json':\n        os.remove(f)",
               echo=False)
    board.mpremote("cp", *[str((SECRETS if f in ("wifi_secrets.py", KEY_FILE) else FW) / f) for f in INSTALL],
                   ":", echo=False)
    print("    Starting it. The motors switch on and hold at full current from here on.")
    ready = watch_start(port)
    if not ready:
        fail("It didn't say it was ready within 90 s (its output is above).")
    ip, fw = ready
    print(f"    ready at {ip}, firmware {fw}")
    servo_setup(ip, a.servo_gpio)

    step(8, "Hub")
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
    finally:
        if _staging is not None:
            shutil.rmtree(_staging, ignore_errors=True)
