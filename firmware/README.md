# Plotter firmware

MicroPython for the ESP32-C3. It joins your Wi-Fi, takes G-code and set-up commands over TCP port 2323, plans the motion with look-ahead so curves come out smooth, and drives the two TMC2209s and the pen servo. It updates itself over Wi-Fi from the hub, and rolls a bad update back on its own.

| File | |
|---|---|
| `agent.py` | Hardware layer: driver set-up over UART, step generation, geometry, safe area. **Wiring and motor positions are set at the top.** |
| `server.py` | Wi-Fi G-code server: queue, motion planner, pen servo, status, firmware updates, boot announcement |
| `fwsafe.py` | The safety net for over-the-air updates: trial boots and rollback |
| `boot.py`, `main.py` | Start-up: count boots, start the server, roll back if a new build crashes |
| `bringup.py` | A gentle wiring test, run over USB before the first install. Never copied to the board |
| `wifi_secrets.example.py` | Copy to `wifi_secrets.py` and fill in your Wi-Fi details |
| `fw_key.py` | The firmware-update key. **Not in the repository:** the hub makes it on its first run (or run `python3 -m hub.firmware`). Gitignored |

## First install (USB)

You need [`esptool`](https://github.com/espressif/esptool) and [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) (`pipx install esptool mpremote`). Run everything below from this folder (`cd firmware`).

**Power while on USB.** The 12 V supply feeds the buck, and the buck feeds the ESP32's 5V pin, which on many C3 boards is joined to USB's 5 V. So for every step below, take the one wire from the buck's output to the ESP32's **5V** pin off, even with the supply switched off (USB would otherwise push 5 V back into the buck, the servo and the 12 V side). Leave everything else connected, grounds included: the board then runs from USB, and the buck still feeds the servo when the 12 V supply is on. If you fitted the diode in [the hardware guide](../hardware/README.md#things-that-matter), there's nothing to take off. The 12 V supply can be on or off for flashing; the wiring test in step 2 needs it on, and the drivers only talk with it on.

On Linux, if the port is refused, add yourself to the `dialout` group (`sudo usermod -aG dialout $USER`, then log in again).

1. **Put MicroPython on the board.** Download the ESP32-C3 build from [micropython.org/download/ESP32_GENERIC_C3](https://micropython.org/download/ESP32_GENERIC_C3/) (1.24 or later; developed on 1.29), then:

   ```sh
   esptool --chip esp32c3 erase-flash
   esptool --chip esp32c3 --baud 460800 write-flash 0 ESP32_GENERIC_C3-*.bin
   ```

   (esptool 4.x spells these `erase_flash` and `write_flash`.) If esptool can't find the board, add `--port /dev/ttyACM0` (or your port). If it still can't connect, hold the board's BOOT button while you plug it in, then let go. Drop `--baud 460800` if flashing fails partway.

2. **Test the wiring, gently.** Switch the 12 V supply on, with the belts off the pulleys (or the gondola resting on something), then:

   ```sh
   mpremote mount . exec "import bringup"
   ```

   [`bringup.py`](bringup.py) runs from your computer without installing anything. It checks that both drivers answer and report no faults, wiggles the pen servo, then turns each motor a quarter turn out and back, slowly and at 250 mA (the plotter draws at 600 mA). It tells you what to change if a motor is the wrong one or turns the wrong way, and leaves the motors off. It uses the pins and directions at the top of `agent.py`, so if it suggests changing one, edit it and run it again.

3. **Set your Wi-Fi and your motor positions.**

   ```sh
   cp wifi_secrets.example.py wifi_secrets.py     # then edit it
   ```

   Set `HUB` in it to the hub computer's address, so the plotter finds the hub by itself.

   Make sure `fw_key.py` is here. The hub makes it on its first run; if you haven't run the hub yet, make it now (from the project folder, one level up):

   ```sh
   (cd .. && python3 -m hub.firmware)
   ```

   Set `MOTOR_A`, `MOTOR_B`, `BOARD_W` and `BOARD_H` at the top of `agent.py` (see [the hardware guide](../hardware/README.md#geometry)), and the pins if your wiring differs.

4. **Copy the files across and watch it start:**

   ```sh
   mpremote cp agent.py server.py homing.py fwsafe.py boot.py main.py wifi_secrets.py fw_key.py :
   mpremote repl          # then press Ctrl-D to restart it; Ctrl-] leaves
   ```

   As it starts, it prints its address (`READY: G-code server on 192.168.1.50 port 2323 …`). Note that the motors switch on and hold from here on, at full current.

5. **Unplug the USB cable, then put the buck's wire back on the 5V pin** (switch the 12 V supply off to do it). Switch on, and it starts on its own. With `HUB` set, it announces itself and the hub picks it up. Otherwise, put its address in the hub's Settings tab. From now on, firmware updates go over Wi-Fi.

If the drivers don't answer (motor power off, wiring), the server still starts and reports it, and it retries every few seconds. So you can always reach it to find out what's wrong.

## Updates over Wi-Fi

After the first install, update from the hub: **Settings → Plotter firmware → Update firmware**. The hub sends `agent.py`, `server.py` and `homing.py` from this folder, **precompiled** to MicroPython bytecode (`.mpy`, with [mpy-cross](https://pypi.org/project/mpy-cross/), a hub dependency) when the board's MicroPython can load what it makes (the board reports its bytecode version in `STATUS` as `mpy`). The board then never compiles its own source, which roughly doubles the RAM it has free (about 43 KB → 100 KB on 1.29). It runs whichever of `x.py` or `x.mpy` is there (MicroPython prefers the `.py`, so an update to `.mpy` puts the `.py` aside, and a rollback brings it back). A board without `mpy` in its STATUS (older firmware) is sent source first; the next update switches it to `.mpy`. Going back from `.mpy` to source isn't done automatically, as it can't be rolled back cleanly: set `firmware.precompile` to `false` in the hub's settings to do it on purpose. Keep `mpy-cross` at the board's MicroPython version (or older within the same bytecode version). The board checks each file's hash, swaps them in, and restarts on trial (about 30 s in all; the motors hold the pen still meanwhile). If the new build crashes, fails to start twice, or isn't up and answering within 90 s, the board restores the previous files and restarts again.

`boot.py`, `main.py` and `fwsafe.py` are the safety net itself, so they only ever change over USB.

**The update key.** Every update carries a key, and the board refuses any update without the right one, so nobody else on your network can replace its firmware. The key is a random string in `fw_key.py`, in this folder:

- **Made for you.** The hub makes it the first time it starts (`ensure_key()` in `hub/firmware.py`), or run `python3 -m hub.firmware` from the project folder. Each copy of the project gets its own; it's never committed (it's in `.gitignore`) and only your user can read it.
- **One file, both ends.** The hub reads the key from this file when it sends an update, and the board imports the same file, copied across with the others at first install. There's nothing to type in or keep in step.
- **No key on the board, no updates.** A board without `fw_key.py` refuses every update ("firmware updates are off") until you copy the file over USB. Boards set up before `fw_key.py` existed may have `FW_KEY` in `wifi_secrets.py`; that still works.
- **Changing it.** With the hub running and the plotter connected, run `python3 -m hub.firmware rotate` from the project folder. It makes a new key, sends the board the new `fw_key.py` as an update signed with the old key, waits for it to restart, and only then switches the local file over. If the board doesn't come back, the local key stays as it was. Over USB instead: delete `fw_key.py`, run `python3 -m hub.firmware`, then `mpremote cp fw_key.py :` and `mpremote reset`.

## Protocol

Connect to TCP port 2323 and send one command per line. Every line gets exactly one reply: `ok …` or `error: …`. The hub is normally the only client, but you can talk to the plotter directly with `nc plotter.local 2323`.

**G-code** uses page coordinates: mm from the paper's top-left, x right, y down.

| | |
|---|---|
| `G0 X Y [F]` / `G1 X Y [F]` | travel / draw, F in mm/min |
| `G90` / `G91` | absolute / relative |
| `G20` / `G21` | inches / mm |
| `G4 P<ms>` | pause |
| `G92 X Y` | the pen is at X, Y |
| `M3` / `M5` | pen down / up |
| `M2` / `M30` | end |

Pen changes (`M6 T<n>`) never reach the firmware: the hub stops the job there, asks for the pen, and sends an `M5` in its place so the line count still matches.

Moves are queued (40 lines ahead) and planned with look-ahead, so the reply only waits when the queue is full. That is the flow control.

**Set-up and control** uses board coordinates: mm from the board's top-left.

| | |
|---|---|
| `STATUS` (or `?`) | JSON: state, pen position, queue, firmware version, boot number, motors… |
| `PEN x y` | the pen is at board x, y now |
| `PAPER x y` | the paper's top-left is at board x, y |
| `JOG dx dy [mm/s]`, `GOTO x y [mm/s]` | manual moves |
| `STOP` (or `!`), `PAUSE`, `RESUME` | stop clears the queue and lifts the pen |
| `HOLD`, `RELEASE` | motors on / off (off drops the gondola) |
| `MOTORS ax ay bx by` | motor positions |
| `SCALE steps_per_mm` | belt calibration |
| `CHOP [STEALTH\|SPREAD\|HYBRID [mm/s]]` | the drivers' chopper mode (saved). `HYBRID 40` (the default) is quiet stealthChop below 40 mm/s and spreadCycle, which keeps its torque at speed, above it. `HOME` always runs in stealthChop |
| `SAVE` | keep the pen position, motor positions and scale across restarts |
| `SERVO gpio up_us down_us` | pen servo (saved); `LIFT UP`/`LIFT DOWN` moves it, `SERVOTEST us` tries a position |
| `LIFTEXTRA us` | lift the pen this much further than the up position (not saved; the hub sends each pen's own) |
| `CRADLE SET` / `CRADLE x y` / `CRADLE CLEAR` | the resting cradle is where the pen is now / at x, y / forget it (saved) |
| `PARK [mm]`, `UNPARK` | go into the cradle and slacken both belts by 5 mm / take the slack back in and lift out. Any move or G-code while parked unparks first |
| `INCRADLE` | the gondola was put in the cradle by hand, belts just taut: the position is known again |
| `FWBEGIN` / `FWDATA` / `FWEND` / `FWCOMMIT` / `FWABORT` | firmware update (the hub does this) |
| `PING` | `ok pong` |

On start-up the board sends a UDP message, `{"polarplot": 1, "ip", "port", "boot", "fw"}`, to the hub on port 2324. The hub learns the board's address from it and notices restarts, which means the pen position needs checking, unless the plotter was parked in its cradle. The parked flag and slack are saved, so the position is known again after a power cut.

## Running it without a plotter

[`tools/fake_plotter.py`](../tools/fake_plotter.py) runs this firmware on your computer with the hardware stubbed out, for working on the hub or the web client.
