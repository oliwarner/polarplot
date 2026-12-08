#!/usr/bin/env python3
"""Run the real plotter firmware on this computer, with the hardware stubbed out, for working on the
hub and web client without a plotter (or for a demo).

    python3 tools/fake_plotter.py [--port 2323] [--speed 5 | --fast]
    POLARPLOT_PLOTTER=127.0.0.1:2323 uv run python -m hub

Moves take as long as they would on the plotter (it busy-waits like the real step loop, so it
keeps one CPU core busy while moving); --speed runs the clock faster, for demos, and --fast makes
every move instant. Its saved state (pen position, servo...) goes in ~/.cache/polarplot-fake/.
"""
import argparse
import os
import sys
import time
import types
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware"


def stub_machine():
    m = types.ModuleType("machine")

    class Pin:
        OUT = 1
        IN = 0

        def __init__(self, *a, **k):
            pass

        def on(self):
            pass

        def off(self):
            pass

        def value(self, v=None):
            return 0

    class UART:
        def __init__(self, *a, **k):
            pass

    class PWM:
        def __init__(self, *a, **k):
            self.last = None

        def duty_u16(self, v=None):
            if v is not None:
                self.last = v
            return self.last

        def deinit(self):
            pass

    class Timer:
        ONE_SHOT = 0

        def __init__(self, *a):
            pass

        def init(self, **k):
            pass

        def deinit(self):
            pass

    def reset():
        print("(the firmware asked for a reset: restart fake_plotter.py)", flush=True)
        os._exit(3)

    m.Pin, m.UART, m.PWM, m.Timer, m.reset = Pin, UART, PWM, Timer, reset
    sys.modules["machine"] = m


def micropython_time(fast, speed=1.0):
    if fast:
        time.sleep_us = time.sleep_ms = lambda n: None
        time.ticks_us = time.ticks_ms = lambda: 0
        time.ticks_add = lambda a, b: a
        time.ticks_diff = lambda a, b: 0
    else:
        def nap(seconds):                 # time.sleep() can't do microseconds: spin for short waits
            if seconds < 0.002:
                end = time.perf_counter() + seconds
                while time.perf_counter() < end:
                    pass
            else:
                time.sleep(seconds)
        time.sleep_us = lambda n: nap(n / 1e6 / speed)
        time.sleep_ms = lambda n: nap(n / 1e3 / speed)
        time.ticks_us = lambda: int(time.perf_counter() * 1e6 * speed)
        time.ticks_ms = lambda: int(time.perf_counter() * 1e3 * speed)
        time.ticks_add = lambda a, b: a + b
        time.ticks_diff = lambda a, b: a - b


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=2323)
    ap.add_argument("--speed", type=float, default=1.0, help="run this many times faster than the real plotter")
    ap.add_argument("--fast", action="store_true", help="instant moves")
    args = ap.parse_args()

    state = Path.home() / ".cache" / "polarplot-fake"
    state.mkdir(parents=True, exist_ok=True)
    os.chdir(state)                       # the firmware keeps its JSON files in the current folder
    stub_machine()
    micropython_time(args.fast, args.speed)
    sys.modules["wifi_secrets"] = types.SimpleNamespace(SSID="", PASSWORD="", HOSTNAME="fake", HUB="127.0.0.1")
    sys.path.insert(0, str(FIRMWARE.parent))
    from hub.firmware import ensure_key
    ensure_key(FIRMWARE)                  # the same fw_key.py as the hub's, so updates work against the fake
    sys.path.insert(0, str(FIRMWARE))

    import fwsafe
    fwsafe.boot()                         # what boot.py does: count the boot, so the hub sees a restart
    import agent
    agent.Bus.read = lambda self, addr, reg: 0x21000000      # drivers answer: version 0x21 (TMC2209)
    agent.Bus.write = lambda self, *a: None
    import server
    server.PORT = args.port
    print(f"fake plotter on 127.0.0.1:{args.port} ({'instant' if args.fast else 'real-time' if args.speed == 1 else f'{args.speed:g}x speed'} moves)", flush=True)
    server.main()


if __name__ == "__main__":
    main()
