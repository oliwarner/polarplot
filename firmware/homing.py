# homing.py - HOME: find the pen with no measuring, by paying both belts out until each one
# jams against its stop at full extension. StallGuard (the TMC2209's load reading) tells when
# each motor has stalled. Loaded by server.py only when HOME runs, as RAM is tight.
#
#   HOME                 pay out to the stops; the pen is then at the learned stop point
#   HOME LEARN           the same, from a known pen position (PEN x y): measure and save the stop lengths
#   HOME FORGET          forget them
#   options: speed=mm/s ma=mA max=mm (maxa= maxb=: each belt's own) drop=fraction (drop=0 only logs and runs to max)

import json
import time
import asyncio
from array import array
from math import sqrt

import agent as hw

# Each belt has a stop that jams at full extension. HOME pays both out until StallGuard says each
# motor has stalled against its stop. StallGuard4 only works in stealthChop, and only while moving.
HOME_SPEED_MM_S = 30       # StallGuard's reading grows with speed; too slow and it's all noise
HOME_RUN_MA = 300          # a weaker motor stalls sooner and harder against the stop
HOME_SAMPLE_US = 5000      # one load reading every this long (the two motors take turns)
HOME_SETTLE_MM = 15        # ignore readings for this far after each (re)start: speed-up and stealthChop tuning
HOME_DROP = 0.5            # a stall is a reading below this fraction of the motor's running average ...
HOME_CONFIRM = 3           # ... this many times in a row
HOME_FLOOR = 50            # ... and below this (a jam reads near 0; slowing down after a pause only halves it)
HOME_MAX_MM = 1300         # never pay out more than this
HOME_LOG = 1500            # readings kept per motor for the report
HOME_SLICE_US = 120000     # let the network run after about this much stepping
HOME_RESUME_MM_S = 10      # after a pause (the network's turn) start again at this speed, not from rest


def _nothing():
    pass


_CRC = _REV = None


def _crc(b, i):
    """The TMC UART crc8 of b[i:i+7], by table: the bit-by-bit one is too slow between steps.
    (It takes each byte's bits low first into a left-shifting crc: the usual table crc of the
    bytes' bit mirrors.)"""
    global _CRC, _REV
    if _CRC is None:
        _REV = bytes(sum(((v >> j) & 1) << (7 - j) for j in range(8)) for v in range(256))
        _CRC = bytes(hw.crc8(bytes([_REV[v]])) for v in range(256))
    c = 0
    for k in range(i, i + 7):
        c = _CRC[c ^ _REV[b[k]]]
    return c


class HomeRun:
    """Pays both cords out at a steady speed, reading each driver's StallGuard value over UART
    between steps (without waiting for the replies), and stops each motor once its reading
    collapses: its cord has jammed against its stop. run() works in slices so the caller can let
    the network run in between. Every step is counted (contact[] is the count at the first low
    reading of the stall), so from a known start position it measures the stop lengths."""

    def __init__(self, ag, speed, ma, max_mm, drop, sample_us=HOME_SAMPLE_US):
        self.ag, self.bus, self.p = ag, ag.bus, ag.plot
        self.sps = speed * hw.STEPS_PER_MM
        self.acc = hw.RECOVER_ACC                 # 300 mm/s^2, as the planner
        self.v0 = 5 * hw.STEPS_PER_MM
        mm = max_mm if isinstance(max_mm, (list, tuple)) else (max_mm, max_mm)
        self.max_a, self.max_b = int(mm[0] * hw.STEPS_PER_MM), int(mm[1] * hw.STEPS_PER_MM)
        self.settle = int(HOME_SETTLE_MM * hw.STEPS_PER_MM)
        self.drop = drop
        self.floor = HOME_FLOOR
        self.sample_us = sample_us      # 0: no readings at all (to time the stepping on its own)
        self.n = [0, 0]                 # steps paid out
        self.done = [False, False]
        self.contact = [None, None]
        self.base = [0.0, 0.0]          # running average of each motor's reading while running freely
        self.low = [0, 0]               # readings in a row below drop x base
        self.first_low = [0, 0]
        self.log = (array("H"), array("H"), array("H"), array("H"))   # A mm*10, A sg, B mm*10, B sg
        self.why = ""
        self.k = 0                      # steps since the last (re)start, for the ramp and settling
        self.since = 0
        self.turn = 0                   # whose reading is next
        self.pending = None
        self.buf = b""
        self.t_req = 0
        self.reqs = []
        self.us = 0                     # time spent stepping
        self.restarts = 0               # hold-ups long enough to restart the ramp
        v0, acc, sps = self.v0, self.acc, self.sps
        nramp = int((sps * sps - v0 * v0) / (2 * acc)) + 1 if sps > v0 else 1
        self.ramp = array("H", (int(1_000_000 / sqrt(v0 * v0 + 2 * acc * i)) for i in range(min(nramp, 4000))))
        self.cruise = int(1_000_000 / sps)
        vr = HOME_RESUME_MM_S * hw.STEPS_PER_MM
        self.k_resume = max(0, int((vr * vr - v0 * v0) / (2 * acc))) if vr > v0 else 0
        self.stat = [0, 0, 0, 0, 0]     # requests sent, replies, timeouts, bytes in, worst lateness (us)
        for addr in (hw.ADDR_A, hw.ADDR_B):
            msg = bytearray([0x05, addr, hw.REG_SG_RESULT])
            msg.append(hw.crc8(msg))
            self.reqs.append(bytes(msg))
            # StallGuard4 only reads in stealthChop: hold it there (finish() puts CHOP's mode back)
            self.bus.write(addr, hw.REG_GCONF, (1 << 6) | (1 << 7))
            self.bus.write(addr, hw.REG_TPWMTHRS, 0)
            self.bus.write(addr, hw.REG_TCOOLTHRS, 0xFFFFF)
            self.bus.write(addr, hw.REG_SGTHRS, 0)
            self.bus.write(addr, hw.REG_IHOLD_IRUN, hw.cs_from_ma(hw.HOLD_RMS_MA) | (hw.cs_from_ma(ma) << 8) | (8 << 16))
        p = self.p
        p.dir_a.value(0 if hw.INVERT_A else 1)          # both cords OUT
        p.dir_b.value(0 if hw.INVERT_B else 1)
        p.cur_dir_a = 0 if hw.INVERT_A else 1
        p.cur_dir_b = 0 if hw.INVERT_B else 1
        time.sleep_us(100)

    def finish(self):
        for addr in (hw.ADDR_A, hw.ADDR_B):
            hw.configure(self.bus, addr)
            self.bus.write(addr, hw.REG_TCOOLTHRS, 0)

    def over(self):
        return self.done[0] and self.done[1]

    def _poll(self, now):
        """One small piece of UART work: send a read request, or collect its reply."""
        u = self.bus.uart
        if self.pending is None:
            if self.sample_us <= 0 or time.ticks_diff(now, self.t_req) < self.sample_us // 2:
                return
            m = self.turn
            self.turn ^= 1
            if self.done[m]:
                return
            n = u.any()
            if n:
                u.read(n)                              # read(n) of what's there: a bare read() waits out the timeout
            u.write(self.reqs[m])
            self.stat[0] += 1
            self.pending, self.buf, self.t_req = m, b"", now
            return
        n = u.any()
        if n:
            got = u.read(n)
            self.stat[3] += len(got)
            self.buf += got
            b = self.buf
            for i in range(len(b) - 7):
                if b[i] == 0x05 and b[i + 1] == 0xFF and b[i + 2] == hw.REG_SG_RESULT and _crc(b, i) == b[i + 7]:
                    self.stat[1] += 1
                    self._reading(self.pending, int.from_bytes(b[i + 3:i + 7], "big") & 0x3FF)
                    self.pending = None
                    return
        if time.ticks_diff(now, self.t_req) > 30000:
            self.stat[2] += 1
            self.pending = None                        # lost: ask again

    def _reading(self, m, sg):
        n = self.n[m]
        lg = self.log
        if len(lg[2 * m]) < HOME_LOG:
            lg[2 * m].append(min(65535, n * 10 // int(hw.STEPS_PER_MM)))
            lg[2 * m + 1].append(sg)
        if n < self.settle or self.drop <= 0 or self.k < len(self.ramp):
            return                                     # still speeding up (or back up after a pause): it reads low then
        if self.base[m] == 0:
            self.base[m] = float(sg)
            return
        if sg < self.drop * self.base[m] and sg < self.floor:
            if self.low[m] == 0:
                self.first_low[m] = n
            self.low[m] += 1
            if self.low[m] >= HOME_CONFIRM:
                self.done[m] = True
                self.contact[m] = self.first_low[m]
        else:
            self.low[m] = 0
            self.base[m] += 0.1 * (sg - self.base[m])

    def run(self, budget_us):
        """Step for about budget_us, or until both motors have stalled. Kept lean (the speed
        ramp is a table, counters are local, the UART is looked at every few steps): MicroPython
        can't do much more than this between steps at speed."""
        p = self.p
        step_a, step_b = p.step_a, p.step_b
        ticks_us, ticks_diff, ticks_add, sleep_us = time.ticks_us, time.ticks_diff, time.ticks_add, time.sleep_us
        ramp, cruise = self.ramp, self.cruise
        nr = len(ramp)
        poll = self._poll
        n0, n1 = self.n
        da, db = n0, n1
        k = self.k
        ma_, mb_ = self.max_a, self.max_b
        t0 = t = ticks_us()
        if ticks_diff(t, self.since) > hw.RECOVER_AFTER_US:
            k = min(k, self.k_resume)                   # after the network's turn: back up to speed from a walk
        worst = self.stat[4]
        a, b = not self.done[0], not self.done[1]
        sa = step_a.on if a else _nothing             # a motor that's done gets no pulses
        sb = step_b.on if b else _nothing
        i = 0
        while a or b:
            sa()
            sb()
            sleep_us(2)
            step_a.off()
            step_b.off()
            k += 1
            t = ticks_add(t, ramp[k] if k < nr else cruise)
            i += 1
            if i & 3 == 0:                              # every 4th step: counts, UART, limits, time
                if a:
                    n0 += 4
                if b:
                    n1 += 4
                self.n[0], self.n[1], self.k = n0, n1, k
                if n0 >= ma_ and not self.done[0] or n1 >= mb_ and not self.done[1]:
                    for m, nn, lim in ((0, n0, ma_), (1, n1, mb_)):
                        if nn >= lim and not self.done[m]:
                            self.done[m] = True
                            self.why = "belt %s went %d mm without a stall" % ("AB"[m], lim / hw.STEPS_PER_MM)
                now = ticks_us()
                poll(now)
                k = self.k
                a, b = not self.done[0], not self.done[1]
                sa = step_a.on if a else _nothing
                sb = step_b.on if b else _nothing
                if ticks_diff(now, t0) > budget_us:
                    break
            late = ticks_diff(ticks_us(), t)
            if late > 0:
                if late > worst:
                    worst = late
                if late > hw.RECOVER_AFTER_US:
                    k = min(k, self.k_resume)           # held up (Wi-Fi, GC): from a walk again
                    self.restarts += 1
                t = ticks_us()
            else:
                while ticks_diff(t, ticks_us()) > 0:
                    pass
        r = i & 3                                       # steps since the last count
        if r:
            if not self.done[0]:
                n0 += r
            if not self.done[1]:
                n1 += r
        self.n[0], self.n[1], self.k = n0, n1, k
        self.stat[4] = worst
        p.sa += n0 - da
        p.sb += n1 - db
        self.since = ticks_us()
        self.us += ticks_diff(self.since, t0)

    def report(self):
        lg = self.log
        out = {"run_ms": self.us // 1000, "restarts": self.restarts,
               "uart": dict(zip(("sent", "replies", "timeouts", "bytes", "worst_late_us"), self.stat))}
        for m, name in ((0, "A"), (1, "B")):
            mm, sg = lg[2 * m], lg[2 * m + 1]
            k = max(1, len(mm) // 80)
            idx = list(range(0, max(0, len(mm) - 25), k)) + list(range(max(0, len(mm) - 25), len(mm)))
            out[name] = {"paid_mm": round(self.n[m] / hw.STEPS_PER_MM, 1),
                         "contact_mm": None if self.contact[m] is None else round(self.contact[m] / hw.STEPS_PER_MM, 1),
                         "base": round(self.base[m]), "readings": len(mm),
                         "log": [[mm[i] / 10, sg[i]] for i in idx]}
        return out


async def home(mc, args):
    """HOME [LEARN|FORGET] [speed=mm/s] [ma=mA] [max=mm] [drop=fraction]: pay both belts out
    until StallGuard sees each one jam against its stop. With the stop lengths learned, the pen
    is then at a known place. LEARN (from a known pen position) measures and saves them;
    drop=0 only logs the readings and runs to max."""
    global hw
    import agent as hw                            # main.py reloads agent when it restarts the server
    import server as srv
    ag, w = mc.ag, mc.w
    opts = {}
    words = []
    for a in args:
        if "=" in a:
            k, v = a.split("=", 1)
            opts[k.lower()] = float(v)
        else:
            words.append(a.upper())
    if "FORGET" in words:
        ag.stops = None
        ag.save()
        return "stop lengths forgotten"
    learn = "LEARN" in words
    mc.need_idle()
    if ag.park_slack is not None:
        raise ValueError("parked: UNPARK first")
    start = None
    if w.ready():
        x, y = ag.seated_xy()
        start = w.lengths_for(x, y)
    if learn and start is None:
        raise ValueError("LEARN needs the pen position: send PEN x y first")
    max_mm = opts.get("max", HOME_MAX_MM)
    if start and ag.stops and "max" not in opts:  # it knows roughly how far: don't go much past
        max_mm = max(ag.stops[0] - start[0], ag.stops[1] - start[1]) + 150
    lim = [max(1.0, min(opts.get(k, max_mm), HOME_MAX_MM)) for k in ("maxa", "maxb")]   # each belt's own limit
    HOME_FLOOR_ = opts.get("floor")
    run = HomeRun(ag, max(5.0, min(opts.get("speed", HOME_SPEED_MM_S), 60.0)),
                  int(max(100, min(opts.get("ma", HOME_RUN_MA), 700))),
                  lim, opts.get("drop", HOME_DROP),
                  int(opts.get("sample", HOME_SAMPLE_US)))
    if HOME_FLOOR_ is not None:
        run.floor = HOME_FLOOR_
    ep = mc.epoch
    mc.error = ""
    mc.homing = True
    try:
        if mc.servo:
            await mc.set_pen(False)
        run.since = time.ticks_us()
        while not run.over():
            if ep != mc.epoch:
                run.why = "stopped by STOP"
                break
            run.run(HOME_SLICE_US)
            await asyncio.sleep(0)
    finally:
        run.finish()
        mc.homing = False
        mc.tx = None
        mc.u_exit = srv.VMIN
    out = run.report()
    stalled = run.contact[0] is not None and run.contact[1] is not None
    out["why"] = "both belts at their stops" if stalled else (run.why or "no stall seen")
    measured = None
    if stalled and start:
        measured = [round(start[i] + run.contact[i] / hw.STEPS_PER_MM, 1) for i in (0, 1)]
    out["measured_stops"] = measured
    if stalled and learn:
        ag.stops = measured
    use = ag.stops or measured                    # not learned yet: the count still says where it is
    if stalled and use:
        xy = w.xy_from_lengths(*use)
        if xy is None:
            raise ValueError("saved stop lengths don't meet: HOME FORGET, then HOME LEARN")
        w.set_home(*xy)
        mc.p.sa = mc.p.sb = 0
        out["pen"] = [round(xy[0], 1), round(xy[1], 1)]
        ag.save()
    elif run.drop > 0:
        # The motors may have skipped at a stop, so the step count can't be trusted.
        w.home = None
        out["pen"] = None
    else:
        xy = ag.where()
        out["pen"] = [round(v, 1) for v in xy] if xy else None
    return json.dumps(out)
