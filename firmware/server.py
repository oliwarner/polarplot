# server.py - Wi-Fi G-code server for the polargraph. Needs agent.py (the hardware layer).
#
# Connect to TCP port 2323 and send one line at a time; every line gets one reply, "ok ..." or
# "error: ...". G-code lines are queued (up to MAX_QUEUE ahead) and executed with look-ahead, so
# curves are drawn smoothly: the reply only waits when the queue is full (flow control).
#
# G-code subset (mm, page coordinates: origin at the paper's top-left, x right, y down):
#   G0/G1 X Y F   G90/G91 absolute/relative   G20/G21 units   G4 P<ms>   G92 X Y (here is X,Y)
#   M2/M30 end, M3/M5 pen down/up (the servo, see SERVO).  Arcs (G2/G3): the hub flattens them.
# Setup / control commands (one per line):
#   STATUS (or ?)   STOP (or !)   PAUSE   RESUME   PING
#   PEN x y         the pen is at BOARD x y now        PAPER x y   paper top-left on the board
#   JOG dx dy [mm/s]  relative move in board mm      GOTO x y [mm/s]  absolute move in board mm        MOTORS ax ay bx by   SCALE steps_per_mm
#   HOLD  RELEASE  SAVE  CORD a b [mm/s]  SG
#   SWAP [ON|OFF]   the motor cables are in each other's driver sockets: drive A (left) from socket B (saved)
#   SERVO gpio up_us down_us [down_ms up_ms]   pen-lift servo on that GPIO (saved). The servo is eased
#                              between positions over down_ms / up_ms so the pen lands softly;  SERVO alone
#                              reports the settings;  LIFT UP|DOWN  move it by hand
#   LIFTEXTRA [us]             lift the pen this much further than SERVO's up position (not saved: the
#                              hub sets it for each pen, as some holders need more clearance); 0 = none
#   SERVOTEST us [ms]          ease the servo to a pulse width (500-2500 us) to find the up/down positions
# Resting cradle (an open-topped cup, ideally cone-shaped, that the gondola sits in when not drawing):
#   CRADLE SET      the gondola is sitting in the cup now: remember this position (saved)
#   CRADLE x y | CRADLE CLEAR | CRADLE   set it by number / forget it / report it
#   PARK [mm]       lift the pen, go above the cup, lower into it, then pay out a little more cord on
#                   both motors (PARK_SLACK_MM) so the cup carries the weight. The position is saved
#                   with a "parked" flag, so it survives a power cut: the pen is known at the next boot.
#   UNPARK          wind that cord back in and lift out. Any move or G-code line while parked does
#                   this first by itself.
#   INCRADLE        manual reset after the position was lost: release the motors, sit the gondola in
#                   the cup by hand, turn each pulley until its cord is just taut, then send this.
# Firmware over the air (needs the key in fw_key.py; only when idle):
#   FWBEGIN key name size sha256 | FWDATA <base64> | FWEND | FWCOMMIT key (swaps the files in, restarts)
#   FWABORT. A failed update rolls itself back (fwsafe.py).
# Boot announcement: a UDP message straight to the hub on port 2324 ({"polarplot": 1, "ip", "port",
# "boot", "fw"}). The hub's address is learned from its connections (kept in hub_addr.json); until then
# HUB in wifi_secrets.py is used, if set.
# Copy wifi_secrets.example.py to wifi_secrets.py and fill it in before first use.

import binascii
import hashlib
import json
import os
import socket
import time
try:
    import asyncio
except ImportError:                       # older MicroPython
    import uasyncio as asyncio
from math import sqrt

import agent as hw

# Motors on straight away. After a reset the enable pin floats until it's set, and the drivers
# read that as "off": the gondola would sag on its belts for the seconds Wi-Fi takes to connect.
# (A 10k pull-down from EN to GND also covers the moment before any code runs.)
try:
    from machine import Pin as _Pin
    _Pin(hw.PIN_EN, _Pin.OUT, value=0)
except Exception:
    pass

try:
    import fwsafe
except ImportError:                       # running somewhere without the safety net installed
    fwsafe = None



def firmware_key():
    """The firmware-update key: FW_KEY in fw_key.py, which the hub makes on its first run and which is
    copied to the board with the other files (never committed). Boards set up before it existed may
    have FW_KEY in wifi_secrets.py instead. None found: updates over the air are refused."""
    for mod in ("fw_key", "wifi_secrets"):
        try:
            key = getattr(__import__(mod), "FW_KEY", "")
        except ImportError:
            continue
        if key:
            return key
    return ""


def check_fw_key(given):
    key = firmware_key()
    if not key:
        raise ValueError("firmware updates are off: no fw_key.py on the board (copy it from the hub's firmware folder over USB)")
    if given != key:
        raise ValueError("wrong firmware key")


FW_MODULES = ("agent", "server", "homing")   # the firmware version is computed from these (as .py or, precompiled, .mpy)
FW_PROTECTED = ("boot.py", "fwsafe.py")   # the safety net: never replaced over the air
ANNOUNCE_PORT = 2324


def _exists(name):
    try:
        os.stat(name)
        return True
    except OSError:
        return False


def fw_files():
    """The files the firmware runs from: each module's .py, or its .mpy (MicroPython imports a .py
    in preference to an .mpy, so an .mpy only counts once its .py has been put aside)."""
    return [m + ".py" if _exists(m + ".py") or not _exists(m + ".mpy") else m + ".mpy" for m in FW_MODULES]


def mpy_info():
    """The bytecode this MicroPython loads (sys.implementation._mpy: version, sub-version), so the hub
    can send precompiled .mpy files instead of source: no compiling on the board, so far less RAM."""
    import sys
    v = getattr(sys.implementation, "_mpy", None)
    ver = ".".join(str(x) for x in sys.implementation.version[:3])
    return {"mp": ver, "mpy": [v & 0xFF, (v >> 8) & 3] if v is not None else None, "fw_files": fw_files()}


def fw_version():
    """Short hash of the firmware files, so the hub can tell exactly what is running."""
    h = hashlib.sha256()
    buf = bytearray(512)                  # small chunks: the ESP32 can't spare 15 KB in one piece here
    for name in fw_files():
        h.update(name.encode() + b"\n")
        try:
            with open(name, "rb") as f:
                while True:
                    n = f.readinto(buf)
                    if not n:
                        break
                    h.update(buf[:n])
        except OSError:
            pass
    return binascii.hexlify(h.digest()).decode()[:12]


FW_VERSION = fw_version()
MPY = mpy_info()

PORT = 2323
MAX_QUEUE = 40               # lines accepted ahead of the pen
ACCEL_MM_S2 = 300.0          # pen acceleration / deceleration along a path
VMIN = 5.0                   # mm/s: never slower than this while moving (stick-slip and resonance live below)
CORNER_EXP = 2               # junction speed = VMIN + (v - VMIN) * max(0, cos(turn)) ** CORNER_EXP
LOOKAHEAD = 8                # queued lines examined ahead to plan deceleration
SEG_MM = 4.0                 # long lines are cut into pieces this long (cord length is not linear in x, y)
YIELD_S = 0.03               # let the network run after about this much motion time
DEFAULT_FEED = 1800.0        # mm/min until an F word is seen
RAPID_MM_S = 60.0
MACHINE_CMDS = ("PEN", "PAPER", "MOTORS", "SCALE", "SAVE", "HOLD", "RELEASE", "CORD", "SG", "SWAP", "CHOP")
CONFIG_FILE = "server.json"
PEN_SETTLE_S = 0.06         # extra time for the servo to catch up after it has been eased to its target
SERVO_DOWN_MS = 250         # default time to ease the pen down (slow enough not to slap the board)
SERVO_UP_MS = 150           # ... and up
SERVO_TICK_MS = 20          # one servo frame (50 Hz)
PARK_SLACK_MM = 5.0         # extra cord paid out on both motors once the gondola sits in the cradle
PARK_APPROACH_MM = 20.0     # go this far above the cradle first, then straight down into it
PARK_SPEED_MM_S = 8.0       # the last bit into, and the first bit out of, the cradle
PARK_CORD_MM_S = 4.0        # paying out / winding in the slack


def parse_words(line):
    """'G1 X10.5 Y-2 (note) ; comment' -> [('G','1'), ('X','10.5'), ('Y','-2')]"""
    buf, depth = "", 0
    for ch in line:
        if ch == ";":
            break
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            buf += ch
    words, letter, num = [], None, ""
    for ch in buf.upper():
        if ch.isalpha():
            if letter:
                words.append((letter, num))
            letter, num = ch, ""
        elif ch in "+-.0123456789":
            num += ch
    if letter:
        words.append((letter, num))
    return words


class Machine:
    def __init__(self):
        # The motor drivers only answer when the motor supply is on. Start the network side anyway
        # (status, announcements, firmware updates) and pick the drivers up when the power arrives.
        self.ag = self.w = self.p = None
        self.hw_error = ""
        self.try_hardware()
        self.queue = []
        # queue items are lists: ["move", x, y, mm/s, pen_state_or_None, counted], ["dwell", ms],
        # ["pen", down(, counted)], ["noop"]. Moves are in BOARD mm. Every G-code line makes exactly one
        # counted item; pen lifts made by commands (PARK, LIFT) don't count, so the hub's line count holds.
        self.busy = False
        self.paused = False
        self.abort = False
        self.error = ""
        self.u_exit = VMIN               # speed (mm/s) the pen left the previous line with
        self.since_yield = 0.0
        # Where motion time goes, since boot (STATUS "motion"): us spent stepping, us between the
        # pieces of a moving path (planning, and the network served at each yield), of which us in
        # yields, the longest such gap, and how many gaps were over RECOVER_AFTER_US. While the
        # pen is between pieces it stands still: one core either steps or does everything else.
        self.mstat = [0, 0, 0, 0, 0]     # MOTION RESET zeroes it
        self.t_end = None                # when the last piece of a moving path finished stepping
        self.tx = self.ty = None         # last queued target (board mm)
        self.absolute = True
        self.unit = 1.0
        self.feed = DEFAULT_FEED
        self.pen_down = False
        self.rapid = False
        self.stop_until = 0              # G-code is refused until this time (s) after a STOP
        self.epoch = 0                   # bumped by STOP: cancels lines still waiting for queue space
        self.ip = ""
        self.accepted = 0                # G-code lines queued since power-up
        self.completed = 0               # ... and finished
        self.servo = None
        self.servo_us = (1500, 1000)
        self.servo_ms = (SERVO_DOWN_MS, SERVO_UP_MS)
        self.servo_pos = None            # pulse width (us) last written to the servo
        self.lift_extra = 0.0            # us past "up", away from "down" (LIFTEXTRA: the pen in now)
        self.homing = False
        self.load_config()

    # ---------- state ----------
    def idle(self):
        return not self.queue and not self.busy

    def motion(self):
        ms, p = self.mstat, self.p
        return {"move_s": round(ms[0] / 1e6, 2), "gap_s": round(ms[1] / 1e6, 2), "yield_s": round(ms[2] / 1e6, 2),
                "worst_gap_ms": round(ms[3] / 1000, 1), "long_gaps": ms[4],
                "lost_s": round(p.lost_us / 1e6, 2) if p else 0, "restarts": p.restarts if p else 0}

    def try_hardware(self):
        try:
            self.ag = hw.Agent()
            self.w, self.p = self.ag.world, self.ag.plot
            self.hw_error = ""
            return True
        except Exception as e:
            self.hw_error = "the motor drivers don't answer: is the motor power on? (%s)" % e
            return False

    async def hw_watch(self):
        while self.ag is None:
            await asyncio.sleep(5)
            if self.try_hardware():
                print("motor drivers found: ready to move")

    def status(self):
        if self.ag is None:
            out = {"state": "no_power", "queue": 0, "accepted": self.accepted, "completed": self.completed,
                    "error": self.hw_error, "pen_down": self.pen_down, "servo": self.servo is not None,
                    "fw": FW_VERSION, "boot": _boot_count(), "pen": None, "paper": None,
                    "steps": [0, 0], "motors": [list(hw.MOTOR_A), list(hw.MOTOR_B)],
                    "steps_per_mm": hw.STEPS_PER_MM, "ip": self.ip, "started": _started_now()}
            out.update(MPY)
            return out
        w = self.w
        out = {"state": "paused" if self.paused else ("run" if not self.idle() else "idle"),
               "queue": len(self.queue), "accepted": self.accepted, "completed": self.completed,
               "error": self.error, "pen_down": self.pen_down, "servo": self.servo is not None,
               "fw": FW_VERSION, "boot": _boot_count(),
               "pen": None, "paper": w.paper, "steps": [self.p.sa, self.p.sb],
               "motors": [w.a, w.b], "steps_per_mm": hw.STEPS_PER_MM, "ip": self.ip,
               "cradle": list(self.ag.cradle) if self.ag.cradle else None,
               "parked": self.ag.park_slack is not None, "homing": self.homing,
               "stops": self.ag.stops, "swap": hw.SWAPPED, "fw_last": _fw_last(),
               "started": _started_now(), "chop": [hw.CHOP_MODE, hw.HYBRID_MM_S],
               "max_speed": round(min(hw.MAX_SPEED_MM_S, hw.MAX_STEPS_S / hw.STEPS_PER_MM), 1)}
        out.update(MPY)
        try:
            import gc
            out["mem_free"] = gc.mem_free()           # bytes of MicroPython heap free right now
        except Exception:  # noqa
            pass
        xy = self.ag.where()
        if xy:
            x, y = xy
            out["pen"] = [round(x, 1), round(y, 1)]
            out["tension"] = [round(t, 2) for t in w.tensions(x, y)]
            if w.paper:
                out["page"] = [round(x - w.paper[0], 1), round(y - w.paper[1], 1)]
        return out

    def sync(self):
        """Programmed position follows the real pen whenever nothing is queued."""
        if not self.w.ready():
            raise ValueError("pen position unknown: send PEN x y")
        if self.idle() or self.tx is None:
            self.tx, self.ty = self.ag.seated_xy()

    # ---------- resting cradle ----------
    async def wait_moves(self, ep):
        """Wait until everything queued has been done; fail if STOP or an error got in the way."""
        while not self.idle():
            await asyncio.sleep(0.02)
        if ep != self.epoch:
            raise ValueError("cancelled by STOP")
        if self.error:
            raise ValueError(self.error)

    async def slacken(self, target, ep, save=True):
        """Pay cord out (or wind it in) on both motors until park_slack is `target` steps, in small
        pieces so the network keeps running and park_slack always matches the cords."""
        ag, p = self.ag, self.p
        spm = hw.STEPS_PER_MM
        sps = PARK_CORD_MM_S * spm
        chunk = max(1, int(0.5 * spm))
        while ag.park_slack != target:
            if ep != self.epoch:
                ag.save()
                raise ValueError("cancelled by STOP")
            d = [max(-chunk, min(chunk, target[i] - ag.park_slack[i])) for i in (0, 1)]
            p.move(d[0], d[1], sps, 10 * sps, sps)
            ag.park_slack = [ag.park_slack[0] + d[0], ag.park_slack[1] + d[1]]
            await asyncio.sleep(0)
        if save:
            ag.save()

    def need_idle(self):
        if not self.idle():
            raise ValueError("busy: wait for the plotter to stop moving")

    async def park(self, slack_mm):
        ag, w = self.ag, self.w
        if not ag.cradle:
            raise ValueError("no cradle set: sit the gondola in the cup and send CRADLE SET")
        if ag.park_slack is not None:
            return "already parked"
        ep = self.epoch
        self.error = ""
        await self.wait_moves(ep)
        self.sync()
        cx, cy = ag.cradle
        ax, ay = cx, cy - PARK_APPROACH_MM
        self.queue.append(["pen", False, False])
        self.enqueue_move(ax, ay, RAPID_MM_S, manual=not w.inside(ax, ay))
        self.enqueue_move(cx, cy, PARK_SPEED_MM_S, manual=True)
        await self.wait_moves(ep)
        ag.park_slack = [0, 0]
        n = int(round(max(0.0, min(slack_mm, 30.0)) * hw.STEPS_PER_MM))
        await self.slacken([n, n], ep)
        self.tx = None
        return "parked (%.1f mm of slack)" % slack_mm

    async def unpark(self):
        ag = self.ag
        if ag.park_slack is None:
            return "not parked"
        ep = self.epoch
        await self.wait_moves(ep)
        await self.slacken([0, 0], ep, save=False)    # one write for the whole unpark, not two
        ag.park_slack = None
        ag.save()
        self.tx = None
        if ag.cradle:                                  # straight up out of the cup
            self.sync()
            self.queue.append(["pen", False, False])
            self.enqueue_move(self.tx, self.ty - PARK_APPROACH_MM, PARK_SPEED_MM_S, manual=True)
            await self.wait_moves(ep)
        return "unparked"

    def cradle_cmd(self, args):
        ag = self.ag
        sub = args[0].upper() if args else ""
        if sub == "SET":
            self.need_idle()
            if not self.w.ready():
                raise ValueError("pen position unknown: send PEN x y first")
            x, y = ag.seated_xy()
            ag.cradle = (round(x, 1), round(y, 1))
        elif sub == "CLEAR":
            ag.cradle = None
        elif len(args) == 2:
            x, y = float(args[0]), float(args[1])
            if not self.w.inside_loose(x, y):
                raise ValueError("(%.0f, %.0f) is off the board" % (x, y))
            ag.cradle = (x, y)
        elif args:
            raise ValueError("CRADLE SET | CRADLE x y | CRADLE CLEAR")
        if args:
            ag.save()
        return json.dumps({"cradle": list(ag.cradle) if ag.cradle else None, "parked": ag.park_slack is not None})

    def in_cradle(self):
        """Manual reset: the gondola was put in the cup by hand with both cords just taut."""
        ag = self.ag
        if not ag.cradle:
            raise ValueError("no cradle set")
        self.need_idle()
        self.w.set_home(*ag.cradle)
        self.p.sa = self.p.sb = 0
        ag.park_slack = [0, 0]
        ag.holding = True
        ag.en.value(0)
        self.tx = None
        self.error = ""
        ag.save()
        return "the pen is in its cradle at %.1f %.1f" % ag.cradle

    # ---------- firmware over the air ----------
    def firmware(self, cmd, args):
        if cmd == "FWBEGIN":
            if len(args) != 4:
                raise ValueError("FWBEGIN key name size sha256")
            check_fw_key(args[0])
            if not self.idle():
                raise ValueError("busy: firmware can only be updated while idle")
            name, size, sha = args[1], int(args[2]), args[3].lower()
            if "/" in name or not (name.endswith(".py") or name.endswith(".mpy")) or name in FW_PROTECTED \
                    or name.rsplit(".", 1)[0] + ".py" in FW_PROTECTED:
                raise ValueError("can't replace %s over the air" % name)
            self.fw_abort_current()
            self.fw = {"name": name, "size": size, "sha": sha, "done": 0, "h": hashlib.sha256(),
                       "f": open(name + ".new", "wb")}
            return "ok ready for %s (%d bytes)" % (name, size)
        if cmd == "FWDATA":
            fw = getattr(self, "fw", None)
            if not fw:
                raise ValueError("no FWBEGIN")
            data = binascii.a2b_base64(args[0])
            fw["f"].write(data)
            fw["h"].update(data)
            fw["done"] += len(data)
            return "ok %d" % fw["done"]
        if cmd == "FWEND":
            fw = getattr(self, "fw", None)
            if not fw:
                raise ValueError("no FWBEGIN")
            fw["f"].close()
            self.fw = None
            got = binascii.hexlify(fw["h"].digest()).decode()
            if fw["done"] != fw["size"] or got != fw["sha"]:
                os.remove(fw["name"] + ".new")
                raise ValueError("%s arrived damaged (%d bytes, sha %s...)" % (fw["name"], fw["done"], got[:8]))
            self.fw_staged = sorted(set(getattr(self, "fw_staged", []) + [fw["name"]]))
            return "ok %s staged" % fw["name"]
        if cmd == "FWCOMMIT":
            check_fw_key(args[0] if args else "")
            staged = getattr(self, "fw_staged", [])
            if not staged:
                raise ValueError("nothing staged")
            if not self.idle():
                raise ValueError("busy")
            trial = list(staged)
            for name in staged:
                # the same module in the other form (x.py for a new x.mpy, or the other way round) is put
                # aside too: MicroPython would import x.py over x.mpy. A rollback puts it back.
                base, ext = name.rsplit(".", 1)
                other = base + (".mpy" if ext == "py" else ".py")
                for old in (name, other):
                    if old == other and (other in staged or not _exists(other)):
                        continue
                    try:
                        os.remove(old + ".bak")
                    except OSError:
                        pass
                    try:
                        os.rename(old, old + ".bak")
                    except OSError:
                        pass                      # a new file: nothing to keep
                    if old == other:
                        trial.append(other)
                os.rename(name + ".new", name)
            if fwsafe:
                fwsafe.start_trial(trial)
            try:
                self.ag.save()                    # the pen stays where it is across the restart
            except Exception:
                pass
            asyncio.create_task(self.restart_soon())
            self.fw_staged = []
            return "ok restarting with %s" % ", ".join(staged)
        if cmd == "FWABORT":
            self.fw_abort_current()
            for name in getattr(self, "fw_staged", []):
                try:
                    os.remove(name + ".new")
                except OSError:
                    pass
            self.fw_staged = []
            return "ok aborted"
        raise ValueError("unknown firmware command")

    def fw_abort_current(self):
        fw = getattr(self, "fw", None)
        if fw:
            try:
                fw["f"].close()
                os.remove(fw["name"] + ".new")
            except OSError:
                pass
        self.fw = None

    async def restart_soon(self, note="a restart the hub asked for (firmware update)"):
        await asyncio.sleep(0.5)                  # let the reply reach the hub first
        try:
            with open(RESET_NOTE, "w") as f:
                f.write(note)
        except OSError:
            pass
        import machine
        machine.reset()

    def enqueue_move(self, x, y, speed, pen=None, counted=False, manual=False):
        if manual:                                   # you are driving by eye: only rule out nonsense
            if not self.w.inside_loose(x, y):
                raise ValueError("(%.0f, %.0f) is off the board" % (x, y))
        elif not self.w.inside(x, y):
            raise ValueError("(%.0f, %.0f) is outside the safe area" % (x, y))
        self.queue.append(["move", x, y, max(1.0, min(speed, hw.MAX_SPEED_MM_S)), pen, counted])
        self.tx, self.ty = x, y

    # ---------- pen servo ----------
    def load_config(self):
        try:
            with open(CONFIG_FILE) as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            return
        if cfg.get("servo"):
            self.setup_servo(*cfg["servo"], save=False)

    def setup_servo(self, pin, up_us, down_us, down_ms=None, up_ms=None, save=True):
        from machine import Pin, PWM
        for us in (up_us, down_us):
            if not 500 <= float(us) <= 2500:
                raise ValueError("servo positions must be 500-2500 us")
        if down_ms is None:
            down_ms, up_ms = self.servo_ms
        elif up_ms is None:
            up_ms = down_ms
        down_ms, up_ms = max(0, min(2000, int(float(down_ms)))), max(0, min(2000, int(float(up_ms))))
        fresh = self.servo is None or self.servo_pin != int(pin)
        if fresh:
            self.servo = PWM(Pin(int(pin)), freq=50)
            self.servo_pin = int(pin)
        self.servo_us = (float(up_us), float(down_us))
        self.servo_ms = (down_ms, up_ms)
        self.pen_down = False
        if fresh:                                    # position unknown: go straight to "up"
            self.servo_duty(self.up_us())
        if save:
            text = json.dumps({"servo": [int(pin), float(up_us), float(down_us), down_ms, up_ms]})
            try:
                with open(CONFIG_FILE) as f:
                    if f.read() == text:
                        return                   # unchanged: don't wear the flash
            except OSError:
                pass
            with open(CONFIG_FILE, "w") as f:
                f.write(text)

    def up_us(self):
        """The pen-up pulse width: SERVO's up, plus the current pen's extra lift (away from down)."""
        up, down = self.servo_us
        return max(500.0, min(2500.0, up - self.lift_extra if up < down else up + self.lift_extra))

    def servo_duty(self, us):
        self.servo.duty_u16(int(us / 20000.0 * 65535))
        self.servo_pos = us

    async def servo_ease(self, target, ms):
        """Move the servo to `target` us over `ms`, easing in and out (smoothstep), so the arm
        starts and arrives gently instead of slamming the pen into the board."""
        start = self.servo_pos if self.servo_pos is not None else target
        n = max(1, int(ms // SERVO_TICK_MS)) if start != target else 1
        for i in range(1, n + 1):
            t = i / n
            self.servo_duty(start + (target - start) * t * t * (3 - 2 * t))
            if i < n:
                await asyncio.sleep(SERVO_TICK_MS / 1000)

    async def set_pen(self, down):
        self.pen_down = down
        if self.servo:
            target = self.servo_us[1] if down else self.up_us()
            if self.servo_pos != target:
                await self.servo_ease(target, self.servo_ms[0 if down else 1])
                await asyncio.sleep(PEN_SETTLE_S)

    # ---------- commands ----------
    async def command(self, text):
        parts = text.split()
        if not parts:
            return "ok"
        cmd, args = parts[0].upper(), parts[1:]
        try:
            if cmd in ("?", "STATUS"):
                return "ok " + json.dumps(self.status())
            if cmd == "SERVOTEST":                 # try a pulse width (us) without saving: for finding up/down
                if not self.servo:
                    raise ValueError("no servo set up: send SERVO gpio up_us down_us first")
                us = max(500.0, min(2500.0, float(args[0])))
                await self.servo_ease(us, float(args[1]) if len(args) > 1 else self.servo_ms[0])
                return "ok servo at %d us" % us
            if cmd == "LIFTEXTRA":                 # immediate, not queued: send it while idle (pen changes)
                if args:
                    self.lift_extra = max(0.0, min(1000.0, float(args[0])))
                    if self.servo and not self.pen_down:
                        await self.set_pen(False)  # already up: go to the new height now
                return "ok %g" % self.lift_extra
            if cmd == "LIFT" and self.ag is None:  # the servo doesn't need motor power
                await self.set_pen(args[0].upper() == "DOWN")
                return "ok"
            if self.ag is None and cmd not in ("PING", "STOP", "!", "PAUSE", "RESUME", "SERVO") and not cmd.startswith("FW"):
                return "error: " + self.hw_error
            if cmd == "MOTION":                    # MOTION [RESET]: where motion time went (see mstat)
                if args and args[0].upper() == "RESET":
                    self.mstat = [0, 0, 0, 0, 0]
                    self.p.lost_us = self.p.restarts = 0
                return "ok " + json.dumps(self.motion())
            if cmd == "PING":
                return "ok pong"
            if self.homing and cmd not in ("STOP", "!"):
                return "error: busy homing (STOP aborts it)"
            if cmd == "HOME":
                import homing                      # loaded only when needed: RAM is tight
                return "ok " + await homing.home(self, args)
            if cmd in ("STOP", "!"):
                self.epoch += 1
                self.stop_until = time.time() + 2     # catches lines already on the wire
                self.queue = []
                self.paused = False
                self.abort = not self.idle()
                return "ok stopped"
            if cmd == "PAUSE":
                self.paused = True
                return "ok paused"
            if cmd == "RESUME":
                self.paused = False
                return "ok resumed"
            if cmd == "CRADLE":
                return "ok " + self.cradle_cmd(args)
            if cmd == "PARK":
                return "ok " + await self.park(float(args[0]) if args else PARK_SLACK_MM)
            if cmd == "UNPARK":
                return "ok " + await self.unpark()
            if cmd == "INCRADLE":
                return "ok " + self.in_cradle()
            if (self.ag is not None and self.ag.park_slack is not None
                    and (cmd in ("JOG", "GOTO") or (cmd[0] in "GM" and cmd not in MACHINE_CMDS))):
                await self.unpark()                    # parked: any move lifts out of the cradle first
            if cmd == "JOG":
                ep = self.epoch
                await self.wait_space()
                if ep != self.epoch or time.time() < self.stop_until:
                    return "error: cancelled by STOP"
                self.sync()
                speed = float(args[2]) if len(args) > 2 else hw.JOG_SPEED_MM_S
                self.enqueue_move(self.tx + float(args[0]), self.ty + float(args[1]), speed, manual=True)
                return "ok"
            if cmd.startswith("FW"):
                return self.firmware(cmd, args)
            if cmd == "GOTO":
                ep = self.epoch
                await self.wait_space()
                if ep != self.epoch or time.time() < self.stop_until:
                    return "error: cancelled by STOP"
                self.sync()
                self.enqueue_move(float(args[0]), float(args[1]), float(args[2]) if len(args) > 2 else 40.0, manual=True)
                return "ok"
            if cmd == "SERVO":
                if args:
                    self.need_idle()
                    self.setup_servo(*args[:5])
                if not self.servo:
                    return "ok no servo"
                return "ok " + json.dumps({"gpio": self.servo_pin, "up": self.servo_us[0], "down": self.servo_us[1],
                                           "down_ms": self.servo_ms[0], "up_ms": self.servo_ms[1], "extra": self.lift_extra})
            if cmd == "LIFT":
                self.queue.append(["pen", args[0].upper() == "DOWN", False])
                return "ok"
            if cmd in MACHINE_CMDS:
                for _ in range(100):                    # up to ~5 s for the queue to drain
                    if self.idle():
                        break
                    await asyncio.sleep(0.05)
                else:
                    return "error: busy"
                reply = self.ag.do(cmd, args)
                self.tx = None
                return "ok " + reply
            ep = self.epoch
            if "G92" in text.upper().replace(" ", ""):
                for _ in range(100):                    # G92 needs the machine idle: wait for earlier lines
                    if self.idle():
                        break
                    await asyncio.sleep(0.05)
            await self.wait_space()
            if ep != self.epoch or time.time() < self.stop_until:
                return "error: cancelled by STOP"
            return self.gcode(text)
        except Exception as e:
            return "error: %s" % e

    async def wait_space(self):
        while len(self.queue) >= MAX_QUEUE:
            await asyncio.sleep(0.02)

    def gcode(self, text):
        words = parse_words(text)
        if not words:
            return "ok"
        vals, motion, pen = {}, False, None
        for letter, num in words:
            if letter in "GM":
                n = int(float(num))
                if letter == "G":
                    if n in (0, 1):
                        motion = True
                        self.rapid = n == 0
                    elif n == 90:
                        self.absolute = True
                    elif n == 91:
                        self.absolute = False
                    elif n == 20:
                        self.unit = 25.4
                    elif n == 21:
                        self.unit = 1.0
                    elif n in (4, 92):
                        vals["G"] = n
                    elif n in (17, 54, 94):
                        pass
                    elif n in (2, 3):
                        raise ValueError("arcs (G%d) are not supported: flatten them in the client" % n)
                    else:
                        raise ValueError("unsupported G%d" % n)
                else:   # M codes
                    if n in (2, 30, 0, 1):
                        pass
                    elif n == 3:
                        pen = True
                    elif n == 5:
                        pen = False
                    else:
                        raise ValueError("unsupported M%d" % n)
            else:
                vals[letter] = float(num)
        if "F" in vals and not (motion and self.rapid):
            self.feed = vals["F"] * self.unit     # F on a travel move doesn't change the drawing speed
        g = vals.get("G")
        if g == 4:
            self.queue.append(["dwell", vals.get("P", vals.get("S", 0) * 1000.0)])
        elif g == 92:
            if not self.idle():
                raise ValueError("G92 only when idle")
            self.sync()
            x, y = vals.get("X"), vals.get("Y")
            px, py = self.w.paper if self.w.paper else (0.0, 0.0)
            self.w.paper = (self.tx - x * self.unit if x is not None else px,
                            self.ty - y * self.unit if y is not None else py)
            self.queue.append(["noop"])
        elif motion and ("X" in vals or "Y" in vals):
            if not self.w.paper:
                raise ValueError("paper position unknown: send PAPER x y (or G92 X0 Y0)")
            self.sync()
            px, py = self.w.paper
            cx, cy = self.tx - px, self.ty - py                     # current page position
            u = self.unit
            if self.absolute:
                nx = vals["X"] * u if "X" in vals else cx
                ny = vals["Y"] * u if "Y" in vals else cy
            else:
                nx = cx + vals.get("X", 0.0) * u
                ny = cy + vals.get("Y", 0.0) * u
            if self.rapid:                            # travel: its own F if given, else the rapid speed
                speed = vals["F"] * self.unit / 60.0 if "F" in vals else RAPID_MM_S
            else:
                speed = self.feed / 60.0
            self.enqueue_move(px + nx, py + ny, speed, pen, True)
        elif pen is not None:
            self.queue.append(["pen", pen])
        else:
            self.queue.append(["noop"])
        self.accepted += 1
        return "ok"

    # ---------- motion ----------
    def exit_speed(self, dx, dy, x1, y1, v_line):
        """Speed (mm/s) the pen may leave queue[0] with. Looks at the next few queued moves: the
        junction speed depends on how sharply the path turns, and the pen must be able to slow down
        (at ACCEL_MM_S2) for whatever junction comes next."""
        q = self.queue
        cx, cy, v_prev = x1, y1, v_line
        raw, lens = [], [0.0]
        for k in range(1, min(len(q), LOOKAHEAD + 1)):
            it = q[k]
            if it[0] != "move":
                break
            ex, ey = it[1] - cx, it[2] - cy
            nl = sqrt(ex * ex + ey * ey)
            if nl < 0.02:
                continue
            ux, uy = ex / nl, ey / nl
            c = dx * ux + dy * uy
            vlim = min(v_prev, it[3])
            raw.append(VMIN + (vlim - VMIN) * (max(0.0, c) ** CORNER_EXP) if vlim > VMIN else vlim)
            lens.append(nl)
            dx, dy, cx, cy, v_prev = ux, uy, it[1], it[2], it[3]
        raw.append(VMIN)                                # the end of what we can see: be able to stop
        j = raw[-1]
        for k in range(len(raw) - 2, -1, -1):
            j = min(raw[k], sqrt(j * j + 2 * ACCEL_MM_S2 * lens[k + 1]))
        return j

    def finish(self, item):
        self.queue.pop(0)
        kind = item[0]
        if (item[5] if kind == "move" else (item[2] if kind == "pen" and len(item) > 2 else True)):
            self.completed += 1

    async def do_line(self, item):
        x1, y1, speed = item[1], item[2], item[3]
        w, p = self.w, self.p
        x0, y0 = w.pos_xy(p.sa, p.sb)
        length = sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2)
        if length < 0.01:
            self.finish(item)
            return
        dx, dy = (x1 - x0) / length, (y1 - y0) / length
        u0 = min(self.u_exit, speed)                    # entry speed: where the last line left off
        u1 = min(self.exit_speed(dx, dy, x1, y1, speed), sqrt(u0 * u0 + 2 * ACCEL_MM_S2 * length))
        n = max(1, int(length / SEG_MM + 0.999))
        seg = length / n
        a2 = 2 * ACCEL_MM_S2
        steps_for, pos, ms = w.steps_for, p, self.mstat
        if u0 <= VMIN:
            self.t_end = None                           # starting from rest: no gap to count
        for i in range(1, n + 1):
            if self.abort or self.paused:
                self.u_exit = VMIN                      # stopped: the pen will restart from rest
                return                                  # a paused line stays queued; resume continues it
            s_mid = (i - 0.5) * seg
            v = min(speed, sqrt(u0 * u0 + a2 * s_mid), sqrt(u1 * u1 + a2 * (length - s_mid)))
            if v < VMIN:
                v = VMIN
            ta, tb = steps_for(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n)
            da, db = ta - pos.sa, tb - pos.sb
            if da or db:
                sps = max(abs(da), abs(db)) / (seg / v)     # steps per second of the busier motor
                t0 = time.ticks_us()
                if self.t_end is not None:
                    g = time.ticks_diff(t0, self.t_end)
                    ms[1] += g
                    if g > ms[3]:
                        ms[3] = g
                    if g > hw.RECOVER_AFTER_US:
                        ms[4] += 1
                pos.move(da, db, sps, 1.0, sps)             # constant speed within the piece
                self.t_end = time.ticks_us()
                ms[0] += time.ticks_diff(self.t_end, t0)
            self.since_yield += seg / v
            if self.since_yield >= YIELD_S:
                self.since_yield = 0.0
                ty = time.ticks_us()
                await asyncio.sleep(0)                      # let the network run
                ms[2] += time.ticks_diff(time.ticks_us(), ty)
        self.u_exit = u1
        self.finish(item)

    async def runner(self):
        while self.ag is None:                    # nothing can move until the drivers answer
            await asyncio.sleep(0.5)
        while True:
            if self.abort and not self.queue:
                self.abort = False
            if self.paused or not self.queue:
                if self.busy and not self.queue:
                    self.busy = False
                    self.u_exit = VMIN
                    try:
                        self.ag.stash()                 # RAM only: no flash write after every move
                    except Exception:
                        pass
                await asyncio.sleep(0.02)
                continue
            self.busy = True
            try:
                item = self.queue[0]
                kind = item[0]
                if kind == "dwell":
                    self.u_exit = VMIN
                    await asyncio.sleep(item[1] / 1000.0)
                    self.finish(item)
                elif kind == "pen":
                    self.u_exit = VMIN
                    await self.set_pen(item[1])
                    self.finish(item)
                elif kind == "noop":
                    self.finish(item)
                else:
                    if item[4] is not None:
                        self.u_exit = VMIN
                        await self.set_pen(item[4])
                        item[4] = None
                    await self.do_line(item)
            except Exception as e:
                self.error = str(e)
                self.queue = []
                self.u_exit = VMIN

    # ---------- network ----------
    async def handle(self, reader, writer):
        remember_hub(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                reply = await self.command(line.decode().strip())
                writer.write((reply + "\n").encode())
                await writer.drain()
        except Exception:
            pass
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


_wlan = None


def wifi_connect():
    global _wlan
    try:
        import network
    except ImportError:
        return "127.0.0.1 (test mode, no Wi-Fi)"
    import wifi_secrets
    if not wifi_secrets.SSID:
        raise SystemExit("Edit wifi_secrets.py: set SSID and PASSWORD, then copy it to the board.")
    wlan = _wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    try:
        wlan.config(hostname=getattr(wifi_secrets, "HOSTNAME", "plotter"))
    except Exception:
        pass
    try:
        # No Wi-Fi power saving: with it the radio sleeps and wakes, and on the single-core C3 the
        # Wi-Fi stack then holds up the step loop for long stretches.
        wlan.config(pm=wlan.PM_NONE)
    except Exception:
        pass
    tries = 0
    while not wlan.isconnected():
        tries += 1
        print("connecting to Wi-Fi %r (try %d) ..." % (wifi_secrets.SSID, tries))
        wlan.connect(wifi_secrets.SSID, wifi_secrets.PASSWORD)
        for _ in range(40):
            if wlan.isconnected():
                break
            time.sleep_ms(500)
        if not wlan.isconnected():
            # e.g. status 202 "auth failed": routers sometimes refuse a device that reconnected a lot.
            # A full radio off/on and a growing pause gets past it.
            print("Wi-Fi failed (status %d): resetting the radio" % wlan.status())
            try:
                wlan.disconnect()
            except Exception:
                pass
            wlan.active(False)
            time.sleep_ms(min(2000 * tries, 20000))
            wlan.active(True)
    ip = wlan.ifconfig()[0]
    print("Wi-Fi connected, IP", ip)
    return ip


async def wifi_watch(m):
    """Reconnect if the router drops us (the server keeps running meanwhile)."""
    while True:
        await asyncio.sleep(10)
        if _wlan is None:
            continue
        try:
            if not _wlan.isconnected():
                import wifi_secrets
                m.ip = ""
                print("Wi-Fi lost, reconnecting...")
                _wlan.connect(wifi_secrets.SSID, wifi_secrets.PASSWORD)
            elif not m.ip:
                m.ip = _wlan.ifconfig()[0]
                print("Wi-Fi back, IP", m.ip)
        except Exception as e:
            print("Wi-Fi watch:", e)


HUB_FILE = "hub_addr.json"


def remember_hub(writer):
    """Remember who connects to us (the hub), so announcements can go straight to it after a reboot."""
    try:
        peer = writer.get_extra_info("peername")[0]
    except Exception:
        return
    if not peer or peer.startswith("127.") or peer == _known_hub():
        return
    try:
        with open(HUB_FILE, "w") as f:
            json.dump({"ip": peer}, f)
    except OSError:
        pass


def _known_hub():
    try:
        with open(HUB_FILE) as f:
            return json.load(f).get("ip")
    except (OSError, ValueError):
        pass
    try:
        import wifi_secrets
        return getattr(wifi_secrets, "HUB", None)        # a starting point for a fresh board
    except ImportError:
        return None


RESET_NOTE = "reset_note.txt"     # written just before a restart we make on purpose, so it isn't taken for a crash


def started():
    """Why the chip last started, worked out once per boot (kept on fwsafe, which outlives server
    restarts): {"why", "code", "uptime_s", "server_starts"}. MicroPython on the ESP32 lumps a few of
    the chip's own reasons together: power-on with brown-out, and a crash (panic) with a deliberate
    machine.reset(); the note file tells the last two apart."""
    keep = fwsafe if fwsafe else hw
    info = getattr(keep, "_started", None)
    if info is None:
        note = None
        try:
            with open(RESET_NOTE) as f:
                note = f.read().strip()
            os.remove(RESET_NOTE)
        except OSError:
            pass
        try:
            import machine
            c = machine.reset_cause()
            why = {machine.PWRON_RESET: "power-on or brown-out (a power dip)",
                   machine.HARD_RESET: ("restarted on purpose: " + note) if note else "crash (panic) or unexplained reset",
                   machine.WDT_RESET: "watchdog: something hogged the processor too long",
                   machine.DEEPSLEEP_RESET: "woke from deep sleep",
                   machine.SOFT_RESET: "soft reset (Ctrl-D over USB)"}.get(c, "unknown (%s)" % c)
        except Exception as e:  # noqa
            c, why = None, "unknown: %s" % e
        info = {"why": why, "code": c, "server_starts": 0}
        keep._started = info
    return info


# STATUS is asked for several times a second, and the pen stands still while it's answered, so it
# mustn't read flash each time: the boot count can't change until the next boot, and the last
# update's result only changes once, when a new build is confirmed.
_BOOT = None
_LAST = [None, None]           # [result, ticks_ms when read]


def _boot_count():
    global _BOOT
    if _BOOT is None:
        _BOOT = fwsafe.boot_count() if fwsafe else 0
    return _BOOT


def _fw_last():
    if not fwsafe:
        return None
    now = time.ticks_ms()
    if _LAST[1] is None or time.ticks_diff(now, _LAST[1]) > 30000:
        _LAST[0], _LAST[1] = fwsafe.last_result(), now
    return _LAST[0]


def _started_now():
    return dict(started(), uptime_s=time.ticks_ms() // 1000)


def _server_started():
    started()["server_starts"] += 1                # more than 1: the server stopped and main.py ran it again


async def announce(m):
    """Tell the hub we're here: quickly after boot, then every 30 s. The hub follows our address if it
    changes, and knows from the boot number that we restarted."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    n = 0
    while True:
        hub = _known_hub()
        if hub:
            msg = json.dumps({"polarplot": 1, "ip": m.ip, "port": PORT, "fw": FW_VERSION,
                              "boot": fwsafe.boot_count() if fwsafe else 0, "started": _started_now()}).encode()
            try:
                s.sendto(msg, (hub, ANNOUNCE_PORT))
            except Exception:
                pass
        n += 1
        await asyncio.sleep(2 if n < 10 else 30)


async def amain():
    ip = wifi_connect()
    m = Machine()
    m.ip = ip
    asyncio.create_task(m.runner())
    if m.ag is None:
        print(m.hw_error)
        asyncio.create_task(m.hw_watch())
    asyncio.create_task(wifi_watch(m))
    await asyncio.start_server(m.handle, "0.0.0.0", PORT)
    print("READY: G-code server on %s port %d, firmware %s" % (ip, PORT, FW_VERSION))
    if fwsafe:
        fwsafe.confirm()                          # a firmware update on trial has come up: keep it
    asyncio.create_task(announce(m))
    while True:
        await asyncio.sleep(3600)


def main():
    _server_started()                          # works out (once per boot) why the chip started, and counts this start
    asyncio.run(amain())


if __name__ == "__main__":
    main()
