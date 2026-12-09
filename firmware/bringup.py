# bringup.py - a gentle first test of freshly wired electronics, over USB. Nothing is installed.
# tools/setup_plotter.py runs it for you; by hand, from this folder, with MicroPython on the board and
# the motor supply switched on:
#
#     mpremote mount . exec "import bringup; bringup.run()"           drivers, servo and motors
#     mpremote mount . exec "import bringup; bringup.run(False)"      drivers only: nothing moves
#
# It uses the pins, UART addresses and directions at the top of agent.py, so edit those first if your
# wiring differs. Run it with the belts off the pulleys (or the gondola resting on something): the
# motors are only lightly powered, and they are switched off again at the end.
#
# It checks, in order:
#   1. both TMC2209s answer on the UART, and report no short, overheating or other fault;
#   2. the pen servo on SERVO_PIN moves a little either side of centre (skip with SERVO_PIN = None);
#   3. each motor on its own turns a quarter of a turn "out" (belt longer) and back, slowly, at low
#      current, so you can see which motor is which and that each one turns the right way.
# Then it says what to change, if anything. Run it as often as you like; it changes nothing on the board.
import time
from machine import Pin, PWM

import agent as hw

RUN_MA = 250                  # far below the 600 mA the plotter draws with: enough to turn a bare motor
HOLD_MA = 150
SPEED_MM_S = 5                # belt speed: a quarter turn (10 mm of belt) takes about 2 s
TURN = 0.25                   # how far each motor turns, in revolutions
SERVO_PIN = 9                 # the pen servo (hardware/README.md); None to leave it alone
SERVO_US = (1500, 1300, 1700, 1500)   # small moves around the centre; the real up/down are set later

REG_IOIN = 0x06
TMC2209_VERSION = 0x21
FAULTS = ((1, "overheated (shut down)"), (0, "nearly overheating"),
          (2, "short to ground on coil A"), (3, "short to ground on coil B"),
          (4, "short on coil A's low side"), (5, "short on coil B's low side"))


def say(*a):
    print(*a)


def pause(s):
    time.sleep_ms(int(s * 1000))


def check_drivers(bus):
    missing = faulty = False
    for name, addr in (("A (left)", hw.ADDR_A), ("B (right)", hw.ADDR_B)):
        ioin = bus.read(addr, REG_IOIN)
        if ioin is None:
            say("  driver %s, UART address %d: NO ANSWER" % (name, addr))
            missing = True
            continue
        ver = ioin >> 24
        drv = bus.read(addr, hw.REG_DRV_STATUS) or 0
        gstat = bus.read(addr, hw.REG_GSTAT) or 0
        faults = [text for bit, text in FAULTS if drv & (1 << bit)]
        if gstat & 4:
            faults.append("charge pump undervoltage (is the motor supply on and big enough?)")
        if ver != TMC2209_VERSION:
            faults.append("reports version 0x%02x, not a TMC2209's 0x21" % ver)
        say("  driver %s, UART address %d: answers%s" % (name, addr, "" if faults else ", no faults"))
        for f in faults:
            say("    ! " + f)
        faulty = faulty or bool(faults)
    if faulty:
        say("""
  A short means a motor cable or coil is wired wrong, or touches the frame: switch the power OFF
  before you touch any motor plug, then check it.""")
    if missing:
        say("""
  A driver that doesn't answer: is the motor supply on? (A TMC2209 without it stays silent.) Check the
  1 kohm resistor between GPIO %d and the shared PDN_UART node, GPIO %d straight to that node, VIO on
  3.3 V, a common ground, and MS1/MS2 setting the addresses (A = 0, B = 1).""" % (hw.PIN_TX, hw.PIN_RX))
    return not (missing or faulty)


def configure_gently(bus):
    hw.RUN_RMS_MA, hw.HOLD_RMS_MA = RUN_MA, HOLD_MA
    for addr in (hw.ADDR_A, hw.ADDR_B):
        hw.configure(bus, addr)
        hw.set_chop(bus, addr, "stealth")         # the quietest and gentlest mode


def wiggle_servo():
    if SERVO_PIN is None:
        return
    say("\n2. Pen servo on GPIO %d: a small wiggle either side of centre." % SERVO_PIN)
    pwm = PWM(Pin(SERVO_PIN), freq=50)
    try:
        for us in SERVO_US:
            pwm.duty_u16(int(us * 65535 // 20000))
            pause(0.6)
    finally:
        pwm.deinit()
    say("  If it didn't move: its signal wire, and the 5 V supply it shares with the board.")


def open_load(bus, addr, bits):
    drv = bus.read(addr, hw.REG_DRV_STATUS)
    return drv is not None and bool(drv & bits)


def turn_each(bus, en):
    p = hw.Plotter()
    steps = int(TURN * hw.FULL_STEPS_PER_REV * hw.MICROSTEPS)
    v = SPEED_MM_S * hw.STEPS_PER_MM
    for name, side, addr, inv in (("A", "LEFT", hw.ADDR_A, "INVERT_A"), ("B", "RIGHT", hw.ADDR_B, "INVERT_B")):
        say("\n3%s. Motor %s should be the %s one. It turns a quarter turn to let its belt OUT, then back."
            % ("a" if name == "A" else "b", name, side))
        say("  (Out: the side of the pulley the belt hangs from, towards the gondola, moves DOWN.)")
        pause(2)
        en.value(0)                                 # drivers on
        pause(0.2)
        if name == "A":
            p.move(steps, 0, v, v * 2, v / 4)
        else:
            p.move(0, steps, v, v * 2, v / 4)
        loose = open_load(bus, addr, 0xC0)          # ola/olb: a coil not connected
        pause(1)
        if name == "A":
            p.move(-steps, 0, v, v * 2, v / 4)
        else:
            p.move(0, -steps, v, v * 2, v / 4)
        pause(0.3)
        en.value(1)                                 # off again before the other one
        if loose:
            say("  ! driver %s saw a coil with nothing on it: check that motor's cable (power OFF first)" % name)
        say("  Was that the motor on the %s? If the one on the %s turned instead, the motor cables are in each other's"
            " sockets:\n  tick 'Left and right motors swapped' in the hub's Control tab later, or swap the"
            " plugs with the power OFF." % (side.lower(), "right" if name == "A" else "left"))
        say("  Did it let the belt OUT first? If it wound it in, set %s = %s at the top of agent.py."
            % (inv, not getattr(hw, inv)))
        say("  Didn't turn but hummed or jittered? One of its coils is wired wrong.")


def run(motors=True):
    en = Pin(hw.PIN_EN, Pin.OUT, value=1)           # motors off while we look around
    say("polarplot bring-up: STEP/DIR A = GPIO %d/%d, B = GPIO %d/%d, EN = %d, UART TX/RX = %d/%d"
        % (hw.PIN_STEP_A, hw.PIN_DIR_A, hw.PIN_STEP_B, hw.PIN_DIR_B, hw.PIN_EN, hw.PIN_TX, hw.PIN_RX))
    say("\n1. Drivers")
    bus = hw.Bus()
    if not check_drivers(bus):
        say("\nStopped before moving anything: fix the drivers first, then run this again.")
        say("BRINGUP: drivers failed")
        return False
    say("BRINGUP: drivers ok")
    configure_gently(bus)
    say("  Set to %d mA, stealthChop, 1/%d microsteps." % (RUN_MA, hw.MICROSTEPS))
    if not motors:
        return True
    wiggle_servo()
    try:
        turn_each(bus, en)
    finally:
        en.value(1)
    say("\nDone, and the motors are off. If everything moved as described, the electronics are good:"
        "\ncarry on with the first install in firmware/README.md.")
    return True


if __name__ == "__main__":
    run()
