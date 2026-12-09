# Plotter firmware

MicroPython for the ESP32-C3. It joins your Wi-Fi, takes G-code and set-up commands over TCP port 2323, plans the motion with look-ahead so curves come out smooth, and drives the two TMC2209s and the pen servo. It updates itself over Wi-Fi from the hub, and rolls a bad update back on its own.

| File | |
|---|---|
| `agent.py` | Hardware layer: driver set-up over UART, step generation, geometry, safe area. **Wiring and motor positions are set at the top.** |
| `server.py` | Wi-Fi G-code server: queue, motion planner, pen servo, status, firmware updates, boot announcement |
| `fwsafe.py` | The safety net for over-the-air updates: trial boots and rollback |
| `boot.py`, `main.py` | Start-up: count boots, start the server, roll back if a new build crashes |
| `bringup.py`, `linktest.py` | A gentle wiring test, and a Wi-Fi and network check, run over USB by `tools/setup_plotter.py` before the firmware is installed. Never copied to the board |
| `wifi_secrets.example.py` | Copy to `wifi_secrets.py` and fill in your Wi-Fi details |
| `fw_key.py` | The firmware-update key. **Not in the repository:** the hub makes it on its first run (or run `python3 -m hub.firmware`). Gitignored |

## First install (USB)

Set up [the hub](../docs/hub-setup.md) first, then do this from the project folder on the hub's computer, with the board on a USB cable.

**Power while on USB.** The 12 V supply feeds the buck, and the buck feeds the ESP32's 5V pin, which on many C3 boards is joined to USB's 5 V. So while the USB cable is in, take the one wire from the buck's output to the ESP32's **5V** pin off, even with the supply switched off (USB would otherwise push 5 V back into the buck, the servo and the 12 V side). Leave everything else connected, grounds included: the board then runs from USB, and the buck still feeds the servo when the 12 V supply is on. If you fitted the diode in [the hardware guide](../hardware/README.md#things-that-matter), there's nothing to take off. Switch the 12 V supply on: the drivers only talk with it on.

Take the belts off the pulleys (or rest the gondola on something), and set `MOTOR_A`, `MOTOR_B`, `BOARD_W` and `BOARD_H` at the top of `agent.py` (see [the hardware guide](../hardware/README.md#geometry)), and the pins if your wiring differs. Calibration in the hub refines the motor positions later.

### Guided setup

```sh
polarplot setup                                   # installed from the .deb
uv run --group flash tools/setup_plotter.py       # or, from the project folder
```

There's nothing to download first: on a new board it puts on the MicroPython build named in [`micropython.json`](micropython.json) (1.29 for the ESP32-C3; the .deb carries it, a checkout downloads it once and checks its SHA-256). `--micropython FILE.bin` flashes another build instead, and `--flash` reflashes a board that already runs MicroPython. The setup goes step by step, stops at the first problem, and says what to do about it:

1. **Which board.** Lists the ESP32s on USB, with what each says it is and its serial number, and asks which is the plotter if there's more than one (with `--yes` it stops instead; `--port` names one). It shows the board's chip and MAC address and asks before going on, and refuses anything that isn't an ESP32-C3. Before erasing, and again before it copies the key and installs, it checks the MAC is still the same board.
2. **MicroPython.** Checks the board runs it. If it doesn't, it says so, names the board, asks, then erases it and flashes MicroPython.
3. **Drivers.** Both TMC2209s answer on the UART and report no short, overheating or undervoltage ([`bringup.py`](bringup.py)). Nothing moves.
4. **Motors.** If you say yes, the servo wiggles, then each motor turns a quarter turn out and back, slowly, at 250 mA (the plotter draws at 600 mA). It says what to change in `agent.py` if a motor is the wrong one or turns the wrong way.
5. **Wi-Fi and the link to the hub.** Asks for your Wi-Fi name and password and writes `wifi_secrets.py` beside the update key (gitignored in a checkout; readable only by you). The board joins the network, sends this computer a packet on the hub's announcement port and takes a connection from it on the plotter's port ([`linktest.py`](linktest.py)), so a firewall or a router that keeps Wi-Fi devices apart shows up now, not later. `HUB` is set to this computer.
6. **Update key.** Makes `fw_key.py` if the hub hasn't yet, copies it to the board over USB, and checks the board's copy matches. The key only ever travels over the cable, and isn't shown.
7. **Install.** Copies the firmware across, restarts the board and shows its output until it says it's ready on Wi-Fi. From here the motors hold at full current. It also sets up the pen servo on GPIO 9 (`--servo-gpio` for another), centred, for you to tune in the hub's Control tab.
8. **Hub.** If the hub is running, points it at the plotter and waits for it to connect.

Then unplug the USB cable, switch the 12 V supply off, put the buck's wire back on the 5V pin, and switch on. The plotter starts by itself and announces itself to the hub. From now on, update its firmware from the hub.

You can run the setup again at any time, for example to change Wi-Fi network. It keeps what the board has saved (pen position, calibration, servo). `--no-motors` skips the motor test, `--port` names the board, and `--hub-ip` sets the hub's address if it runs on another computer (copy its `fw_key.py` here first).

### By hand

If you'd rather not use the setup script, you need [`esptool`](https://github.com/espressif/esptool) and [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) (`pipx install esptool mpremote`). Run these from this folder (`cd firmware`). On Linux, if the port is refused, add yourself to the `dialout` group (`sudo usermod -aG dialout $USER`, then log in again).

1. **Put MicroPython on the board:**

   ```sh
   esptool --chip esp32c3 erase-flash
   esptool --chip esp32c3 --baud 460800 write-flash 0 ESP32_GENERIC_C3-*.bin
   ```

   (esptool 4.x spells these `erase_flash` and `write_flash`.) If esptool can't find the board, add `--port /dev/ttyACM0` (or your port). If it still can't connect, hold the board's BOOT button while you plug it in, then let go. Drop `--baud 460800` if flashing fails partway.

2. **Test the wiring, gently.** Nothing is installed:

   ```sh
   mpremote mount . exec "import bringup; bringup.run()"
   ```

   `bringup.run(False)` checks the drivers without moving anything.

3. **Set your Wi-Fi.** `cp wifi_secrets.example.py wifi_secrets.py`, then fill it in, with `HUB` set to the hub computer's address. Make sure `fw_key.py` is here: the hub makes it on its first run, or run `(cd .. && python3 -m hub.firmware)`.

4. **Copy the files across and watch it start:**

   ```sh
   mpremote cp agent.py server.py homing.py fwsafe.py boot.py main.py wifi_secrets.py fw_key.py :
   mpremote repl          # then press Ctrl-D to restart it; Ctrl-] leaves
   ```

   As it starts, it prints its address (`READY: G-code server on 192.168.1.50 port 2323 …`). Set up the pen servo by sending `SERVO 9 1500 1500` (`nc <address> 2323`), then tune it in the hub's Control tab. With `HUB` set, it announces itself and the hub picks it up. Otherwise, put its address in the hub's Settings tab.

5. **Unplug the USB cable, then put the buck's wire back on the 5V pin** with the supply off, and switch on.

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
| `G0 X Y [F]` / `G1 X Y [F]` | travel / draw, F in mm/min (standard G-code; the hub and the app use mm/s and convert) |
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
