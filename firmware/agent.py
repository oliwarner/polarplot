# agent.py - the plotter's hardware layer: the two TMC2209 drivers (UART set-up and step pulses),
# the polargraph geometry and the safe area. server.py, the Wi-Fi G-code server, is built on it.
# Wiring, currents, microstepping and the motor positions are set below.
#
# Run on its own (import agent; agent.main()) it is a line-based command server on the USB serial
# port, handy for bring-up. It replies "OK ..." or "ERR ..." to each line:
#   PING | STATUS | PEN x y | PAPER x y | GO x y [mm/s] | PAGE x y [mm/s] | JOG dx dy [mm/s]
#   POLY board|page mm/s x y x y ...   one soft-started path through all the points
#   CORD a b [mm/s]  raw cord move, mm, + = out, no safe-area check (for homing experiments)
#   HOLD | RELEASE | SCALE steps_per_mm | SAVE | STOP (aborts a move in progress)
#   SWAP [ON|OFF]   the motor cables are in each other's driver sockets (saved)
#   CHOP [STEALTH|SPREAD|HYBRID [mm/s]]   the drivers' chopper mode (saved; see CHOP_MODE)
# Coordinates: BOARD mm from the board's top-left (x right, y down); PAGE = from the paper's
# top-left (set with PAPER). The safe-area (cord tension) check is applied to every move.

import os
import sys
import time
import json
import select
from array import array
from math import sqrt
from machine import Pin, UART

# ---------------- wiring ----------------
PIN_STEP_A, PIN_DIR_A = 0, 1
PIN_STEP_B, PIN_DIR_B = 3, 4
PIN_EN, PIN_TX, PIN_RX = 5, 6, 7
ADDR_A, ADDR_B = 0, 1
# Motor A is always the LEFT motor and B the RIGHT one. If the motor cables are plugged into each
# other's driver sockets, send SWAP ON (saved in agent.json) rather than re-plugging: it exchanges the
# step/dir pins and UART addresses above. The INVERT_ flags stay with the motor (left/right).
WIRING = ((PIN_STEP_A, PIN_DIR_A, ADDR_A), (PIN_STEP_B, PIN_DIR_B, ADDR_B))
SWAPPED = False
BAUD = 115200

# ---------------- direction: "out" means the cord gets longer ----------------
INVERT_A = True            # set True if motor A's "cord out" turns the wrong way
INVERT_B = False

# ---------------- driver settings ----------------
R_SENSE = 0.11             # ohms; set 0.10 if the sense resistors read R100
RUN_RMS_MA = 600           # motor is rated 0.7 A per phase (450 lost steps at 80-100 mm/s)
HOLD_RMS_MA = 450          # holding current: the same as running. At 250 mA a still motor carrying
                           # a loaded belt (top or far side of the board) slipped about 11 mm
# Chopper mode. stealthChop is near silent but its torque falls away with speed, and it copes badly
# with sudden load changes: that's what loses steps at 80-100 mm/s. spreadCycle keeps its torque at
# speed but hisses. "hybrid" lets the driver switch by itself: stealthChop below HYBRID_MM_S, so
# ordinary drawing stays quiet, and spreadCycle above it for fast drawing and travel. StallGuard
# only works in stealthChop, so HOME forces stealthChop whatever this says. Change it on a running
# plotter with CHOP (saved in agent.json); this is only the default for a board that never had one.
CHOP_MODE = "hybrid"       # "stealth", "spread" or "hybrid"
HYBRID_MM_S = 40.0         # hybrid: belt speed (mm/s, the busier motor) where spreadCycle takes over
MICROSTEPS = 16            # real pulses at 1/16; the driver interpolates to 256 (smoother than 1/4)
INTERPOLATE = True

# ---------------- geometry (EDIT) ----------------
FULL_STEPS_PER_REV = 200
CORD_MM_PER_REV = 40.0     # mm of cord per motor revolution (20T GT2 pulley = 40 mm)
MIN_TENSION = 0.2          # refuse positions where a cord would carry less than this x the gondola weight
MAX_TENSION = 5.0          # ... or more than this (cords nearly in line)
                           # (worked out from the first circle: 80 tall x 47 wide at r=30)

# ---------------- motion ----------------
JOG_SIZES_MM = [1, 5, 10, 25, 50]
JOG_SPEED_MM_S = 25
JOG_ACCEL_MM_S2 = 200
GO_SPEED_MM_S = 60         # gondola speed for goto and trace
SEG_MM = 2.0               # a straight XY line is cut into segments this long
RAMP_SEGS = 6              # segments used to speed up and slow down along a path
MAX_STEPS_S = 12000        # safety cap on the step rate of the busier motor (150 mm/s at 80 steps/mm)
RECOVER_AFTER_US = 3000    # a hold-up longer than this mid-move counts as a stop: ramp back up after it
RECOVER_V0 = 400           # steps/s to restart from (5 mm/s)
RECOVER_ACC = 24000        # steps/s^2 back up to speed (300 mm/s^2, the planner's acceleration)
OLD_MICROSTEPS = 4         # what agent.json files written before the 1/16 change used

# ---------------- the board ----------------
# ONE coordinate system for the pen: BOARD mm, origin at the board's top-left corner, x right,
# y down. Mark a ruler along the top and left edges so you can read positions off the board.
BOARD_W, BOARD_H = 600.0, 1200.0
MOTOR_A = (21.5, 32.0)       # left cord exit in board mm: fitted from drawn squares (+-3 mm; refine with a grid)
MOTOR_B = (578.5, 32.0)       # right cord exit

SAVE_FILE = "agent.json"
MAX_SPEED_MM_S = 150       # no command may exceed this. In stealthChop only, 100 mm/s held over 1.5 m lost
                           # 130 steps at 600 mA; spreadCycle above HYBRID_MM_S should do better. The
                           # calibration speed test (hub) finds what a given plotter really manages
DRAW_SPEED_MM_S = 30        # default speed for POLY

REG_GCONF, REG_GSTAT = 0x00, 0x01
REG_IHOLD_IRUN, REG_TPOWERDOWN, REG_TPWMTHRS = 0x10, 0x11, 0x13
REG_CHOPCONF, REG_DRV_STATUS = 0x6C, 0x6F
REG_TCOOLTHRS, REG_SGTHRS, REG_SG_RESULT = 0x14, 0x40, 0x41

MRES = {256: 0, 128: 1, 64: 2, 32: 3, 16: 4, 8: 5, 4: 6, 2: 7, 1: 8}

STEPS_PER_MM = FULL_STEPS_PER_REV * MICROSTEPS / CORD_MM_PER_REV


def crc8(data):
    crc = 0
    for byte in data:
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if (crc >> 7) ^ (byte & 1) else (crc << 1) & 0xFF
            byte >>= 1
    return crc


class Bus:
    def __init__(self):
        self.uart = UART(1, baudrate=BAUD, tx=PIN_TX, rx=PIN_RX, timeout=10)

    def _drain(self):
        while self.uart.any():
            self.uart.read()

    def write(self, addr, reg, value):
        msg = bytearray([0x05, addr, reg | 0x80, (value >> 24) & 0xFF, (value >> 16) & 0xFF,
                         (value >> 8) & 0xFF, value & 0xFF])
        msg.append(crc8(msg))
        self._drain()
        self.uart.write(msg)
        time.sleep_ms(3)
        self._drain()

    def read(self, addr, reg):
        msg = bytearray([0x05, addr, reg])
        msg.append(crc8(msg))
        self._drain()
        self.uart.write(msg)
        buf = b""
        deadline = time.ticks_add(time.ticks_ms(), 60)
        while time.ticks_diff(deadline, time.ticks_ms()) > 0:
            chunk = self.uart.read()
            if chunk:
                buf += chunk
            for i in range(len(buf) - 7):
                if buf[i] == 0x05 and buf[i + 1] == 0xFF and buf[i + 2] == reg:
                    frame = buf[i:i + 8]
                    if crc8(frame[:7]) == frame[7]:
                        return int.from_bytes(frame[3:7], "big")
            time.sleep_ms(1)
        return None


def cs_from_ma(ma):
    cs = int(round(32 * (ma / 1000) * 1.41421 * (R_SENSE + 0.02) / 0.325)) - 1
    return max(0, min(31, cs))


def tpwmthrs(mm_s):
    """TPWMTHRS for a belt speed: the driver compares it with TSTEP, the time between 1/256
    microsteps in 12 MHz clocks, and uses stealthChop while TSTEP >= TPWMTHRS (slower than this)."""
    return max(1, min(0xFFFFF, int(12_000_000 / (mm_s * STEPS_PER_MM * (256 // MICROSTEPS)))))


def set_chop(bus, addr, mode=None):
    """Put a driver in a chopper mode ("stealth", "spread" or "hybrid"; default CHOP_MODE)."""
    mode = mode or CHOP_MODE
    gconf = (1 << 6) | (1 << 7)                    # pdn_disable (UART), mstep_reg_select
    if mode == "spread":
        gconf |= 1 << 2                            # en_spreadCycle
    bus.write(addr, REG_GCONF, gconf)
    bus.write(addr, REG_TPWMTHRS, tpwmthrs(HYBRID_MM_S) if mode == "hybrid" else 0)


def configure(bus, addr):
    bus.write(addr, REG_GSTAT, 0x07)
    set_chop(bus, addr)
    bus.write(addr, REG_IHOLD_IRUN,
              cs_from_ma(HOLD_RMS_MA) | (cs_from_ma(RUN_RMS_MA) << 8) | (8 << 16))
    bus.write(addr, REG_TPOWERDOWN, 20)
    chop = bus.read(addr, REG_CHOPCONF)
    if chop is None:
        chop = 0x10000053
    chop = (chop & ~(0xF << 24)) | (MRES[MICROSTEPS] << 24)
    chop = (chop | (1 << 28)) if INTERPOLATE else (chop & ~(1 << 28))
    bus.write(addr, REG_CHOPCONF, chop)


class Plotter:
    """Two stepper axes. Positive steps = cord OUT (longer). Position is counted in steps
    relative to the home point."""

    def __init__(self):
        self.sa = 0
        self.sb = 0
        self.lost_us = 0           # time lost to hold-ups mid-move (the loop was kept from stepping)
        self.restarts = 0          # hold-ups long enough to ramp back up after
        self.wire()

    def wire(self):
        """(Re)claim the step/dir pins for the left (A) and right (B) motor, per SWAPPED."""
        left, right = (WIRING[1], WIRING[0]) if SWAPPED else WIRING
        self.step_a = Pin(left[0], Pin.OUT, value=0)
        self.dir_a = Pin(left[1], Pin.OUT, value=0)
        self.step_b = Pin(right[0], Pin.OUT, value=0)
        self.dir_b = Pin(right[1], Pin.OUT, value=0)
        self.cur_dir_a = self.cur_dir_b = -1       # unknown until first set

    def move(self, da, db, vmax, accel, v0):
        """Coordinated straight-line move of A by da and B by db steps (signed).
        vmax, v0 in steps/s of the busier motor; accel in steps/s^2."""
        na, nb = abs(da), abs(db)
        n = max(na, nb)
        if n == 0:
            return
        changed = False
        if da:
            d = 1 if ((da > 0) != INVERT_A) else 0
            if d != self.cur_dir_a:
                self.dir_a.value(d)
                self.cur_dir_a = d
                changed = True
        if db:
            d = 1 if ((db > 0) != INVERT_B) else 0
            if d != self.cur_dir_b:
                self.dir_b.value(d)
                self.cur_dir_b = d
                changed = True
        if changed:
            time.sleep_us(100)                     # DIR set-up time, only when a direction flipped

        vmax = min(vmax, MAX_STEPS_S)
        v0 = max(20, min(v0, vmax))
        ramp = max(0, min(int((vmax * vmax - v0 * v0) / (2 * accel)) + 1, n // 2))
        delays = array("H", (int(1_000_000 / sqrt(v0 * v0 + 2 * accel * i)) for i in range(ramp)))
        cruise = int(1_000_000 / min(vmax, sqrt(v0 * v0 + 2 * accel * ramp)))
        major_is_a = na >= nb
        minor = nb if major_is_a else na
        step_a, step_b = self.step_a, self.step_b
        err = n >> 1                               # centred: the slower motor's steps fall mid-interval
        rk = -1                                    # >= 0 while ramping back up after a hold-up
        t = time.ticks_us()
        try:
            for i in range(n):
                j = n - 1 - i
                d = delays[i] if i < ramp else (delays[j] if j < ramp else cruise)
                err += minor
                move_minor = err >= n
                if move_minor:
                    err -= n
                if major_is_a:
                    step_a.on()
                    if move_minor:
                        step_b.on()
                else:
                    step_b.on()
                    if move_minor:
                        step_a.on()
                time.sleep_us(5)
                step_a.off()
                step_b.off()
                if rk >= 0:                        # speeding back up after a hold-up
                    rd = int(1_000_000 / sqrt(RECOVER_V0 * RECOVER_V0 + 2 * RECOVER_ACC * rk))
                    if rd > d:
                        d = rd
                        rk += 1
                    else:
                        rk = -1
                t = time.ticks_add(t, d)
                late = time.ticks_diff(time.ticks_us(), t)
                if late > 0:
                    # Held up (the C3 has one core, and Wi-Fi or garbage collection can stop this loop
                    # for milliseconds to seconds). Never fire the missed steps in a burst to catch up,
                    # and after a real stop don't restart at full speed either: a loaded motor stalls
                    # and loses steps for good. Carry on from now, ramping back up to speed.
                    if late > d:
                        t = time.ticks_us()
                        self.lost_us += late
                        if late > RECOVER_AFTER_US:
                            rk = 0
                            self.restarts += 1
                else:
                    while time.ticks_diff(t, time.ticks_us()) > 0:
                        pass
        finally:
            step_a.off()
            step_b.off()
        self.sa += da
        self.sb += db


class World:
    """Geometry in PAGE coordinates: mm, origin at the paper's top-left, x right, y down.
    The two cord exit points A (left) and B (right) can be anywhere, even at different heights.
    Cord lengths are tracked from the home point, where the pen was declared to be."""

    def __init__(self):
        self.a = MOTOR_A
        self.b = MOTOR_B
        self.paper = None            # board position of the paper's top-left corner
        self.anchors_known = True
        self.home = None
        self.la0 = self.lb0 = None

    def ready(self):
        return self.home is not None

    def span(self):
        return sqrt((self.b[0] - self.a[0]) ** 2 + (self.b[1] - self.a[1]) ** 2)

    def lengths_for(self, x, y):
        return (sqrt((x - self.a[0]) ** 2 + (y - self.a[1]) ** 2),
                sqrt((x - self.b[0]) ** 2 + (y - self.b[1]) ** 2))

    def set_anchors(self, a, b):
        self.a, self.b = tuple(a), tuple(b)
        self.anchors_known = True
        if self.home:
            self.set_home(*self.home)

    def set_home(self, x, y):
        self.home = (x, y)
        self.la0, self.lb0 = self.lengths_for(x, y)

    def xy_from_lengths(self, la, lb):
        """Pen position (below the motors) for two cord lengths, or None if they cannot meet."""
        ax, ay = self.a
        d = self.span()
        ux, uy = (self.b[0] - ax) / d, (self.b[1] - ay) / d
        t = (la * la - lb * lb + d * d) / (2 * d)
        h2 = la * la - t * t
        if h2 < 0:
            return None
        h = sqrt(h2)
        return ax + t * ux - h * uy, ay + t * uy + h * ux     # the solution on the y-down side

    def pos_xy(self, sa, sb):
        return self.xy_from_lengths(self.la0 + sa / STEPS_PER_MM, self.lb0 + sb / STEPS_PER_MM)

    def steps_for(self, x, y):
        la, lb = self.lengths_for(x, y)
        return (int(round((la - self.la0) * STEPS_PER_MM)),
                int(round((lb - self.lb0) * STEPS_PER_MM)))

    def tensions(self, x, y):
        """Cord tensions (A, B) in units of the gondola's weight, for a freely hanging pen."""
        la, lb = self.lengths_for(x, y)
        if la < 1 or lb < 1:
            return 0.0, 0.0
        uax, uay = (self.a[0] - x) / la, (self.a[1] - y) / la
        ubx, uby = (self.b[0] - x) / lb, (self.b[1] - y) / lb
        det = uax * uby - ubx * uay
        if abs(det) < 1e-6:
            return 0.0, 0.0
        return ubx / det, -uax / det

    def inside_loose(self, x, y):
        """Bounds for driving by hand: only rule out nonsense (far off the board, on a motor)."""
        la, lb = self.lengths_for(x, y)
        return -60 <= x <= BOARD_W + 60 and -20 <= y <= BOARD_H + 100 and la >= 3 and lb >= 3

    def inside(self, x, y):
        if not (0 <= x <= BOARD_W and 0 <= y <= BOARD_H):
            return False
        ta, tb = self.tensions(x, y)
        if min(ta, tb) < MIN_TENSION or max(ta, tb) > MAX_TENSION:
            return False
        return True


class Abort(Exception):
    pass


poll = select.poll()
poll.register(sys.stdin, select.POLLIN)


def check_abort():
    if poll.poll(0):
        if sys.stdin.readline().strip().upper().startswith("STOP"):
            raise Abort()


def run_path(plot, world, pts, speed):
    """Follow board (x, y) points at a constant gondola speed with a soft start and stop.
    Everything is checked against the safe area before anything moves."""
    pts = list(pts)
    for x, y in pts:
        if not world.inside(x, y):
            raise ValueError("(%.0f, %.0f) is outside the safe area (a cord would go slack)" % (x, y))
    n = len(pts)
    px, py = world.pos_xy(plot.sa, plot.sb)
    try:
        for i, (x, y) in enumerate(pts, 1):
            check_abort()
            seg = max(sqrt((x - px) ** 2 + (y - py) ** 2), 0.01)
            px, py = x, y
            ta, tb = world.steps_for(x, y)
            da, db = ta - plot.sa, tb - plot.sb
            if da == 0 and db == 0:
                continue
            f = max(0.15, min(1.0, i / RAMP_SEGS, (n - i + 1) / RAMP_SEGS))
            v = max(abs(da), abs(db), 1) / (seg / (speed * f))
            plot.move(da, db, v, 1.0, v)
    except Abort:
        raise ValueError("aborted by STOP")


def line_points(plot, world, x, y):
    x0, y0 = world.pos_xy(plot.sa, plot.sb)
    dist = sqrt((x - x0) ** 2 + (y - y0) ** 2)
    if dist < 0.05:
        return []
    n = max(1, int(dist / SEG_MM + 0.999))
    return [(x0 + (x - x0) * i / n, y0 + (y - y0) * i / n) for i in range(1, n + 1)]


class Agent:
    def __init__(self):
        self.en = Pin(PIN_EN, Pin.OUT)      # keep the level it already has: a restart must not release the motors
        self.bus = Bus()
        time.sleep_ms(200)
        for name, addr in (("A", ADDR_A), ("B", ADDR_B)):
            if self.bus.read(addr, 0x06) is None:
                raise RuntimeError("driver %s did not answer on UART" % name)
            configure(self.bus, addr)
        self.plot = Plotter()
        self.world = World()
        self.holding = True
        self.path = []
        self.cradle = None           # board mm where the gondola sits in its cup (see server.py PARK)
        self.park_slack = None       # [steps A, steps B] of cord paid out while parked; None = not parked
        self.stops = None            # [mm A, mm B]: cord lengths with both jammed at their stops (HOME)
        self.saved = None            # what agent.json holds (save() skips writing the same again)
        self.load()
        self.en.value(0)

    def load(self):
        global STEPS_PER_MM
        d = None
        try:
            import fwsafe                              # the server restarted without a reset: the state
            d = json.loads(fwsafe.live_state)          # in RAM is newer than the file
        except (ImportError, AttributeError, ValueError, TypeError):
            pass
        for name in () if d else (SAVE_FILE, SAVE_FILE + ".tmp"):   # .tmp: power lost between remove and rename
            try:
                with open(name) as f:
                    d = json.load(f)
                break
            except (OSError, ValueError):
                pass
        if d is None:
            return
        if d.get("cord_mm_per_rev"):               # stored per revolution, so it survives a microstep change
            STEPS_PER_MM = FULL_STEPS_PER_REV * MICROSTEPS / d["cord_mm_per_rev"]
        elif d.get("steps_per_mm"):                # older file: steps/mm at the old microstepping
            STEPS_PER_MM = d["steps_per_mm"] * MICROSTEPS / OLD_MICROSTEPS
        self.world.paper = tuple(d["paper"]) if d.get("paper") else None
        if d.get("motors"):
            self.world.a, self.world.b = tuple(d["motors"][0]), tuple(d["motors"][1])
        self.cradle = tuple(d["cradle"]) if d.get("cradle") else None
        self.stops = d.get("stops")
        self.set_swap(bool(d.get("swap")))
        if d.get("chop"):
            self.set_chop(*d["chop"])
        if d.get("pen"):
            self.world.set_home(*d["pen"])
            if d.get("parked") is not None:          # in the cradle with the cords slackened by this much
                self.park_slack = list(d["parked"])
                self.plot.sa, self.plot.sb = self.park_slack

    def set_chop(self, mode, mm_s=None):
        global CHOP_MODE, HYBRID_MM_S
        mode = str(mode).lower()
        if mode not in ("stealth", "spread", "hybrid"):
            raise ValueError("CHOP takes STEALTH, SPREAD or HYBRID [mm/s]")
        if mm_s is not None:
            HYBRID_MM_S = max(5.0, min(float(mm_s), 200.0))
        CHOP_MODE = mode
        for addr in (ADDR_A, ADDR_B):
            set_chop(self.bus, addr)

    def set_swap(self, on):
        """Which driver socket drives the left motor: see WIRING. Both drivers are set up alike,
        so only the pins and the UART addresses used for each motor change."""
        global SWAPPED, ADDR_A, ADDR_B
        SWAPPED = on
        ADDR_A, ADDR_B = (WIRING[1][2], WIRING[0][2]) if on else (WIRING[0][2], WIRING[1][2])
        self.plot.wire()

    def seated_xy(self):
        """Where the pen really is: while parked the cords are longer than the pen's position needs."""
        sa, sb = self.plot.sa, self.plot.sb
        if self.park_slack:
            sa, sb = sa - self.park_slack[0], sb - self.park_slack[1]
        return self._xy(self.world.pos_xy(sa, sb))

    @staticmethod
    def _xy(xy):
        # None: the belt lengths can't meet (the position was stale, then the belts were moved freely)
        if xy is None:
            raise ValueError("pen position unknown: the belt lengths don't meet, send PEN x y")
        return xy

    def where(self):
        """The pen position for reports, or None when it's unknown or impossible."""
        if not self.world.ready():
            return None
        try:
            return self.seated_xy()
        except ValueError:
            return None

    def state(self):
        x, y = self.where() or (None, None)
        return json.dumps({"pen": [x, y] if x is not None else None, "paper": self.world.paper,
                           "cradle": list(self.cradle) if self.cradle else None, "parked": self.park_slack, "stops": self.stops,
                           "steps_per_mm": STEPS_PER_MM, "swap": SWAPPED,
                           "chop": [CHOP_MODE, HYBRID_MM_S],
                           "cord_mm_per_rev": FULL_STEPS_PER_REV * MICROSTEPS / STEPS_PER_MM,
                           "motors": [list(self.world.a), list(self.world.b)]})

    def stash(self):
        """Keep the current state in RAM, on fwsafe, which outlives a restart of the server (main.py
        starts it again after a crash) but not a reset. No flash write: the pen position changes
        after every move, and the boards' cheap flash shouldn't be written that often."""
        try:
            import fwsafe
            fwsafe.live_state = self.state()
        except ImportError:
            pass

    def save(self):
        """Write agent.json, only if something in it changed: for settings, parking and the like,
        never just because the pen moved. It's written to a temporary file and renamed over the old
        one, so a power cut mid-write can't leave a half-written file (which would lose the
        calibration as well as the pen position)."""
        text = self.state()
        try:
            import fwsafe
            fwsafe.live_state = text
        except ImportError:
            pass
        if text == self.saved:
            return
        with open(SAVE_FILE + ".tmp", "w") as f:
            f.write(text)
        try:
            os.rename(SAVE_FILE + ".tmp", SAVE_FILE)   # replaces it in one step (littlefs)
        except OSError:                                # a filesystem that won't rename over a file
            os.remove(SAVE_FILE)
            os.rename(SAVE_FILE + ".tmp", SAVE_FILE)
        self.saved = text

    def keep_pen(self):
        """Before changing the geometry: where the pen is now, by the old geometry (or None)."""
        if not self.world.ready() or self.park_slack:
            return None
        return self.world.pos_xy(self.plot.sa, self.plot.sb)

    def restore_pen(self, here):
        """After changing it: the pen is still there, so restart the cord lengths from it."""
        if here:
            self.world.set_home(*here)
            self.plot.sa = self.plot.sb = 0

    def need_pen(self):
        if not self.world.ready():
            raise ValueError("pen position unknown: send PEN x y")

    def need_paper(self):
        if not self.world.paper:
            raise ValueError("paper position unknown: send PAPER x y")

    def speed(self, args, i, default):
        v = float(args[i]) if len(args) > i else default
        return max(1.0, min(v, MAX_SPEED_MM_S))

    def pen_xy(self):
        return self._xy(self.world.pos_xy(self.plot.sa, self.plot.sb))

    def do(self, cmd, args):
        global STEPS_PER_MM
        w, p = self.world, self.plot
        if cmd == "PING":
            return "pong"
        if cmd == "STATUS":
            out = {"pen": None, "paper": w.paper, "steps": [p.sa, p.sb], "holding": self.holding,
                   "steps_per_mm": STEPS_PER_MM, "motors": [w.a, w.b], "chop": [CHOP_MODE, HYBRID_MM_S],
                   "max_speed": round(min(MAX_SPEED_MM_S, MAX_STEPS_S / STEPS_PER_MM), 1)}
            if w.ready():
                x, y = self.pen_xy()
                out["pen"] = [round(x, 1), round(y, 1)]
                out["tension"] = [round(t, 2) for t in w.tensions(x, y)]
                if w.paper:
                    out["page"] = [round(x - w.paper[0], 1), round(y - w.paper[1], 1)]
            return json.dumps(out)
        if cmd == "PEN":
            w.set_home(float(args[0]), float(args[1]))
            p.sa = p.sb = 0
            self.park_slack = None
            return "pen set"
        if cmd == "MOTORS":
            if len(args) != 4:
                raise ValueError("MOTORS ax ay bx by (board mm of the two cord exits)")
            ax, ay, bx, by = [float(v) for v in args]
            if bx - ax < 100:
                raise ValueError("right motor must be well right of the left one")
            here = self.keep_pen()
            w.a, w.b = (ax, ay), (bx, by)
            self.restore_pen(here)
            return "motors set (the pen stays where it was: send PEN if that is wrong)"
        if cmd == "PAPER":
            w.paper = (float(args[0]), float(args[1]))
            return "paper set"
        if cmd in ("GO", "PAGE"):
            self.need_pen()
            x, y = float(args[0]), float(args[1])
            if cmd == "PAGE":
                self.need_paper()
                x, y = x + w.paper[0], y + w.paper[1]
            run_path(p, w, line_points(p, w, x, y), self.speed(args, 2, GO_SPEED_MM_S))
            return "at %.1f %.1f" % self.pen_xy()
        if cmd == "JOG":
            self.need_pen()
            x, y = self.pen_xy()
            run_path(p, w, line_points(p, w, x + float(args[0]), y + float(args[1])),
                     self.speed(args, 2, JOG_SPEED_MM_S))
            return "at %.1f %.1f" % self.pen_xy()
        if cmd == "POLY":
            self.need_pen()
            frame, speed = args[0].lower(), self.speed(args, 1, DRAW_SPEED_MM_S)
            nums = [float(v) for v in args[2:]]
            if len(nums) < 2 or len(nums) % 2:
                raise ValueError("POLY needs x y pairs")
            ox, oy = 0.0, 0.0
            if frame == "page":
                self.need_paper()
                ox, oy = w.paper
            elif frame != "board":
                raise ValueError("POLY frame must be board or page")
            pts = []
            cx, cy = self.pen_xy()
            for i in range(0, len(nums), 2):
                x, y = ox + nums[i], oy + nums[i + 1]
                d = sqrt((x - cx) ** 2 + (y - cy) ** 2)
                k = max(1, int(d / SEG_MM + 0.999)) if d > 0.01 else 0
                pts += [(cx + (x - cx) * j / k, cy + (y - cy) * j / k) for j in range(1, k + 1)]
                cx, cy = x, y
            run_path(p, w, pts, speed)
            return "at %.1f %.1f" % self.pen_xy()
        if cmd == "CORD":
            da, db = float(args[0]), float(args[1])
            if abs(da) > 1500 or abs(db) > 1500:
                raise ValueError("cord move too long")
            sp = self.speed(args, 2, JOG_SPEED_MM_S) * STEPS_PER_MM
            p.move(int(round(da * STEPS_PER_MM)), int(round(db * STEPS_PER_MM)),
                   sp, JOG_ACCEL_MM_S2 * STEPS_PER_MM, 5 * STEPS_PER_MM)
            return "steps %d %d" % (p.sa, p.sb)
        if cmd in ("HOLD", "RELEASE"):
            self.holding = cmd == "HOLD"
            self.en.value(0 if self.holding else 1)
            return "holding" if self.holding else "released (the gondola may fall)"
        if cmd == "SCALE":
            v = float(args[0])
            if not 5 < v < 400:
                raise ValueError("steps/mm out of range")
            here = self.keep_pen()
            STEPS_PER_MM = v
            self.restore_pen(here)
            return "steps_per_mm %.3f" % v
        if cmd == "SAVE":
            self.save()
            return "saved"
        if cmd == "SWAP":                          # SWAP [ON|OFF]: motor cables in each other's sockets
            if args:
                on = args[0].upper() in ("ON", "1", "YES", "TRUE")
                if on != SWAPPED:
                    self.set_swap(on)
                    self.save()
            return "motors swapped (left motor on driver socket B)" if SWAPPED else "motors not swapped"
        if cmd == "CHOP":                          # CHOP [STEALTH|SPREAD|HYBRID [mm/s]] (saved)
            if args:
                self.set_chop(args[0], args[1] if len(args) > 1 else None)
                self.save()
            if CHOP_MODE == "hybrid":
                return "hybrid: stealthChop below %g mm/s, spreadCycle above" % HYBRID_MM_S
            return "stealthChop" if CHOP_MODE == "stealth" else "spreadCycle"
        if cmd == "SG":
            out = {}
            for name, addr in (("A", ADDR_A), ("B", ADDR_B)):
                out[name] = {"sg": self.bus.read(addr, REG_SG_RESULT),
                             "drv": self.bus.read(addr, REG_DRV_STATUS)}
            return json.dumps(out)
        if cmd == "PATHCLR":
            self.path = []
            return "path cleared"
        if cmd == "PATHADD":
            nums = [float(v) for v in args]
            if len(nums) % 2:
                raise ValueError("PATHADD needs x y pairs")
            self.path += nums
            return "n=%d" % (len(self.path) // 2)
        if cmd == "PATHSUM":
            return "n=%d sx=%.1f sy=%.1f" % (len(self.path) // 2, sum(self.path[0::2]), sum(self.path[1::2]))
        if cmd == "PATHRUN":
            if not self.path:
                raise ValueError("no path loaded")
            return self.do("POLY", [args[0], args[1]] + [repr(v) for v in self.path])
        if cmd == "PROBE":
            return self.probe(args)
        if cmd == "DROP":
            return self.drop(args)
        if cmd == "STOP":
            return "idle"
        raise ValueError("unknown command")


    def drop(self, args):
        """DROP max_y [mm_per_s] [run_mA] [chunk_mm]: lower the pen straight down in chunks at low
        current until max_y (board mm) or the safe area ends, logging the load reading of both
        drivers after each chunk. If a cord hits its stop the motor skips steps: the pen position
        is then wrong, so re-declare it (PEN) afterwards."""
        self.need_pen()
        max_y = min(float(args[0]), 900.0)
        speed = self.speed(args, 1, 20)
        ma = int(args[2]) if len(args) > 2 else 250
        chunk = float(args[3]) if len(args) > 3 else 10.0
        bus = self.bus
        for addr in (ADDR_A, ADDR_B):
            bus.write(addr, REG_IHOLD_IRUN, cs_from_ma(HOLD_RMS_MA) | (cs_from_ma(ma) << 8) | (8 << 16))
        log, why = [], "reached max_y"
        x0, y = self.pen_xy()
        try:
            while y + 1e-6 < max_y:
                y = min(y + chunk, max_y)
                try:
                    run_path(self.plot, self.world, line_points(self.plot, self.world, x0, y), speed)
                except ValueError as e:
                    why = str(e)
                    break
                log.append([round(y), bus.read(ADDR_A, REG_SG_RESULT), bus.read(ADDR_B, REG_SG_RESULT)])
        finally:
            for addr in (ADDR_A, ADDR_B):
                configure(bus, addr)
        return json.dumps({"why": why, "model_pen": [round(v, 1) for v in self.pen_xy()],
                           "steps": [self.plot.sa, self.plot.sb], "log": log})

    def probe(self, args):
        """PROBE A|B chunk_mm mm_per_s max_mm [run_mA]: pay out ONE cord in chunks at low current,
        reading StallGuard after each chunk, until the reading collapses (the cord has jammed
        against its stop) or max_mm is reached. Raw: ignores the safe area, so the pen position
        is unknown afterwards (re-declare it)."""
        which = args[0].upper()
        addr = ADDR_A if which == "A" else ADDR_B
        chunk, speed = float(args[1]), self.speed(args, 2, 15)
        max_mm, ma = min(float(args[3]), 600.0), int(args[4]) if len(args) > 4 else 250
        steps = int(round(chunk * STEPS_PER_MM))
        v = speed * STEPS_PER_MM
        bus, p = self.bus, self.plot
        bus.write(addr, REG_GCONF, (1 << 6) | (1 << 7) | (1 << 2))        # spreadCycle
        bus.write(addr, REG_TCOOLTHRS, 0xFFFFF)
        bus.write(addr, REG_SGTHRS, 0)
        bus.write(addr, REG_IHOLD_IRUN, cs_from_ma(HOLD_RMS_MA) | (cs_from_ma(ma) << 8) | (8 << 16))
        sgs, out, why = [], 0.0, "reached max_mm"
        try:
            while out < max_mm:
                check_abort()
                if self.world.ready():              # never leave the board or let a cord go slack
                    nx, ny = self.world.pos_xy(p.sa + (steps if which == "A" else 0),
                                               p.sb + (steps if which == "B" else 0))
                    ta, tb = self.world.tensions(nx, ny)
                    if not (0 <= nx <= BOARD_W and 0 <= ny <= BOARD_H) or min(ta, tb) < 0.1:
                        why = "next chunk would leave the board or slacken a cord (%.0f, %.0f)" % (nx, ny)
                        break
                p.move(steps if which == "A" else 0, steps if which == "B" else 0, v, 1.0, v)
                out += chunk
                sgs.append(bus.read(addr, REG_SG_RESULT))
                if len(sgs) >= 6 and None not in sgs:
                    base = sum(sgs[1:4]) / 3
                    if sgs[-1] < 0.4 * base and sgs[-2] < 0.4 * base:
                        why = "stall detected"
                        break
        except Abort:
            why = "aborted by STOP"
        finally:
            configure(bus, addr)
        return json.dumps({"cord": which, "paid_out_mm": out, "why": why, "sg": sgs})


def main():
    agent = Agent()
    print("READY")
    while True:
        line = sys.stdin.readline()
        if not line:
            time.sleep_ms(50)
            continue
        parts = line.split()
        if not parts:
            continue
        try:
            print("OK " + agent.do(parts[0].upper(), parts[1:]))
        except Exception as e:
            print("ERR %s" % e)


if __name__ == "__main__":
    main()
