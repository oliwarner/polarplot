# AGENTS.md: a guide to this codebase

This is for anyone, human or coding agent, about to change Polar Plot. It covers where things are, how they fit together, and what will catch you out. The [README](README.md) is for users; [docs/design.md](docs/design.md) has the longer reasoning behind the hub.

## The machine, in one paragraph

A pen holder (the **gondola**) hangs on two belts. Each belt goes up to a stepper motor in a top corner of a board: **motor A is always the left one and B the right**. Wind a belt in and the pen moves towards that motor; let it out and gravity pulls the pen away. Every point on the board corresponds to one pair of belt lengths, so drawing means turning "go to x, y" into "make belt A this long and belt B that long", many times a second, with both motors finishing together. A small servo pushes the pen onto the board or lifts it off.

## The three programs

```
 web app (browser) ──HTTP/WebSocket──►  hub (Python, on a PC)  ──TCP 2323, one line at a time──►  firmware (ESP32-C3)
```

1. **`firmware/`: the plotter's brain.** MicroPython on an ESP32-C3. It knows belt lengths, steps, the servo and Wi-Fi. It does no image processing at all.
2. **`hub/`: the always-on helper.** A FastAPI service. It owns the plotter connection, stores jobs, turns pictures, PDFs and drawings into G-code, streams jobs to the plotter, and pretends to be a network printer.
3. **`web/`: the face.** Svelte 5. It only talks to the hub, never to the plotter.

The hub is the plotter's **only** client. Nothing else should hold the TCP connection while the hub is running.

## Where things are

| You want to change… | Look in |
|---|---|
| Pins, currents, microstepping, chopper mode, speeds, motor directions, geometry | `firmware/agent.py`, the constants at the top |
| How a command is handled on the plotter | `firmware/server.py` `command()`; low-level machine commands are in `agent.py` `Agent.do()` |
| Motion planning (look-ahead, ramps, step pulses) | `server.py` (queue and planner), `agent.py` `Plotter.move()` (pulses) |
| Over-the-air updates and rollback | `server.py` `firmware()`, `fwsafe.py`, and on the hub side `hub/firmware.py` |
| First install over USB (flash, wiring and network checks, key, install) | `tools/setup_plotter.py`, which runs `firmware/bringup.py` and `firmware/linktest.py` on the board through `mpremote mount` (neither is ever installed) |
| Belt-stop homing (experimental) | `firmware/homing.py`, loaded only when `HOME` is sent |
| Pictures → lines | `img2gcode.py` (the algorithms), `hub/pipeline.py` (jobs, pens, colours) |
| Cutting the subject out of a photo | `hub/cutout.py` (U²-Net via OpenCV DNN; the model is downloaded on first use, not committed) |
| Shapes and lettering | `hub/drawing.py`, fonts in `hub/fonts/` |
| PDFs, SVGs and the network printer | `hub/documents.py` (an SVG is turned into a one-page PDF with `rsvg-convert`, then handled exactly like a PDF), `hub/printer.py`, `hub/print_job.py` |
| G-code from elsewhere | `hub/gcode.py` (rewrites any G-code into the plotter's small dialect) |
| The queue, starting and stopping | `hub/jobs.py` (storage), `hub/spooler.py` (streaming) |
| Talking to the plotter | `hub/plotter.py` |
| Settings and pen presets | `hub/config.py` |
| Timing model and safe area | `plotmodel.py`, `hub/geometry.py` |
| The geometry maths explained (belts ↔ x, y, tension) | [`docs/geometry.md`](docs/geometry.md); its figures come from `docs/figures.py` (rerun it if the maths or default geometry changes) |
| HTTP endpoints | `hub/app.py` (all of them; see `/docs` on a running hub) |
| The UI | `web/src/lib/*.svelte`, one file per tab or panel |
| Making or editing a job (the steps: Picture, Size and position, Drawing, Print) | `web/src/lib/NewJob.svelte`; the Print step is `PrintPanel.svelte`, shared with the job list |
| Autosaves (the editor's unsaved work) | `hub/autosave.py` (kept on the hub, a week at most), `web/src/lib/autosave.js` |
| Calibration maths | `hub/calibration.py` (in the app), `tools/calibrate.py` and `tools/calsession.py` (command line) |

## How a drawing happens

1. A picture arrives in the web app. The hub runs `pipeline.py` in a **worker process** (OpenCV must not block the server), which calls into `img2gcode.py` to get paths and then writes G-code into a job folder (`~/.local/share/polarplot/jobs/<id>/`).
2. The job sits in the queue as a draft. **Nothing ever starts by itself**: someone has to put paper up and press Start. That's deliberate, so don't add auto-start.
3. The spooler sends the job's G-code a few lines ahead of the pen. The firmware queues up to 40 lines and replies `ok` once a line is *queued*, not drawn; the hub tracks real progress from `STATUS`.
4. On the plotter, `server.py` splits each line into short segments, converts every segment to belt lengths, and `agent.py` makes the step pulses for both motors together.

## Coordinates

- **Board mm**: from the board's top-left corner, x to the right, **y down**. This is what the firmware thinks in.
- **Page mm**: from the paper's top-left corner (the paper's position is set with `PAPER`). G-code from jobs is in page mm.
- The plotter only stores belt lengths, as step counts. "Where the pen is" is worked out from those plus the motor positions. Tell it where the pen is with `PEN x y` or "The pen is here" in the UI.
- **Positive steps mean belt out (longer).**

## The weird bits

### Firmware (MicroPython on a small chip)

- **RAM is tight.** The board compiles Python source on boot, and big files have run it out of memory, which makes an update roll back. That's why `homing.py` is a separate module imported only when needed, and why the hub precompiles to `.mpy` when it can. Keep the hot modules lean.
- **MicroPython isn't CPython.** Some things that work on your computer fail on the board: tuple slices with a step (`t[::-1]` raises "only slices with step=1"), many stdlib modules, f-string corner cases. `python -m py_compile` passing proves nothing; run it on the fake plotter or the real thing.
- **Module globals are mutated on purpose.** `STEPS_PER_MM`, `ADDR_A`/`ADDR_B` and `SWAPPED` in `agent.py` change at runtime (calibration, `SWAP`). Other modules read them as `hw.NAME` (attribute access at call time). **Never `from agent import ADDR_A`**: you'd keep a stale copy.
- **New `Agent.do()` commands must also be added to `MACHINE_CMDS` in `server.py`**, or the server treats them as G-code.
- **Device state lives in JSON files on the board**: `agent.json` (pen, paper, motors, belt scale, cradle, parked, swap, stops) and `server.json` (servo). They survive firmware updates. **Keep flash writes rare**: these boards are cheap and their flash may not take many cycles. `agent.json` is written only when a setting changes, on park and unpark, after homing and before a planned restart, never just because the pen moved; `save()` skips writing what's already there. The live pen position is kept in RAM on `fwsafe.live_state` (`Agent.stash()`), which survives main.py restarting the server but not a reset; after a reset the hub asks for the pen to be checked anyway unless it was parked. Old files must keep loading, so `Agent.load()` reads keys defensively, and the step scale is stored per revolution so a microstepping change doesn't break it.
- **The firmware version is a hash** of `agent`, `server` and `homing` (`.py` or `.mpy`). The hub compares it with the files in `firmware/` to offer an update. Any edit there makes the hub show an update as available.
- **`boot.py`, `main.py` and `fwsafe.py` only change over USB.** They're the rollback safety net, so an update can't replace them.
- **Two gitignored files never leave the user's machine and the board.** `firmware/wifi_secrets.py` holds the Wi-Fi password. `firmware/fw_key.py` holds `FW_KEY`, the firmware-update key, which the hub makes on its first run (`ensure_key()` in `hub/firmware.py`, or `python3 -m hub.firmware`). The hub reads the key from that file and the board imports the same file, so there's no setting to keep in step. A board with no key refuses all updates. Neither file is protected from over-the-air replacement, which is how `python3 -m hub.firmware rotate` changes the key without a cable; `server.py` still accepts `FW_KEY` in `wifi_secrets.py` for boards set up before `fw_key.py` existed. Never print the key, put it in settings or the API, or commit it. Both live in `key_dir()` (`hub/firmware.py`): `firmware/` in a checkout, but `~/.local/share/polarplot/firmware/` when the firmware folder is read-only or marked `.packaged` (the .deb's `/opt/polarplot`). `tools/setup_plotter.py` mounts a private copy of `firmware/` with them for the board when they're elsewhere.
- **Packaging** (`packaging/`, `.github/workflows/release.yml`): `build-tree.sh` builds a self-contained tree in `/opt/polarplot` (uv's standalone Python, a venv from `uv.lock`, the MicroPython build pinned in `firmware/micropython.json`, `bin/polarplot`, which finds the tree from its own path); `build-deb.sh` and `build-tarball.sh` package it. The tarball's `install.sh` moves it anywhere by rewriting the venv's `pyvenv.cfg` and script shebangs (symlinks in the tree are relative). `smoke-test.sh` (.deb, Debian/Ubuntu) and `smoke-test-tarball.sh` (Fedora/Arch/openSUSE) install on clean containers and check the hub serves. A `v*` tag matching `pyproject.toml`'s version publishes amd64 and arm64 builds of both to a GitHub Release. Any new top-level module the hub imports must be added to `build-tree.sh`'s file list. OpenCV is `opencv-python-headless` so neither package needs libGL.
- **Motor wiring can be swapped in software** (`SWAP ON`, saved). It exchanges the STEP/DIR pins and UART addresses so that A is still the left motor. The direction flags (`INVERT_A`/`INVERT_B`) stay with the motor, not the socket.
- **Wi-Fi hiccups freeze the plotter for a moment.** After a pause, the motion code ramps back up to speed instead of resuming at full speed, because a loaded motor that restarts abruptly loses steps. Keep that behaviour.
- **Currents and speed caps are hard-won.** The comments next to `RUN_RMS_MA`, `HOLD_RMS_MA` and `MAX_STEPS_S` record what went wrong at lower values (slipping belts, lost steps). Don't lower them casually.
- **The drivers switch chopper mode by speed.** `CHOP_MODE = "hybrid"`: stealthChop (quiet, but weak and easily upset at speed) below `HYBRID_MM_S`, spreadCycle above, via the TMC2209's TPWMTHRS register. `CHOP` changes it at runtime and saves it. Anything that reconfigures a driver should end with `configure()`, which puts the saved mode back.
- **Speeds are mm/s, except in G-code.** Settings, pens, jobs, the API and the UI all use mm/s. G-code's F is mm/min (that's what F means), so convert only where G-code is written (`config.gcode_f`, `img2gcode.program_ops`) or read. Old mm/min values are migrated on load (`config.migrate_speeds`).
- **StallGuard homing is experimental.** It needs stealthChop (so `homing.py` forces it, whatever `CHOP` says), it's noisy at low speed, and driving into the belt stops is loud. Don't make it part of any automatic flow.

### Hub

- **Run it from the project root** (`python -m hub`). `img2gcode.py` and `plotmodel.py` sit at the top level and are imported as plain modules, so the working directory matters. The systemd unit sets it.
- **`hub/static/` is build output, and it's committed** so people can run the hub without Node. After changing anything in `web/`, run `npm run build` in `web/` and commit the result.
- **Settings merge, they don't replace.** `PUT /api/settings` deep-merges into `hub.json`. Pen presets have their own endpoints so a stale Settings page can't resurrect deleted ones.
- **Heavy work runs in worker processes** (`pipeline.py`, `documents.py`). Keep the event loop free: the spooler and the 4 Hz status poll share it.
- **There's no auth.** It's a LAN service: anyone on the network can use the API. The firmware key is deliberately *not* a setting, so the API never hands it out.
- **`POLARPLOT_*` environment variables** point a second hub at other folders and ports, so you can test without touching the real one (see the README's Development section).

### Web app

- Svelte 5 runes (`$state`, `$derived`, `$effect`). Live state comes over a WebSocket into `live.svelte.js`; use `act()` from there to call the API with toasts on success and failure.
- The board view (`Board.svelte`) draws from path data on a `<canvas>`. Previews, zoom and scrubbing are all client-side.
- The job editor autosaves to the hub about a second after each change, under `new-<random>` for a job never saved or the job's id for changes to a saved one. Saving deletes the autosave; so does the hub, after a week or once the job has been saved since. A tab remembers its open editor in `sessionStorage`, so a refresh reopens it. Anything new you add to the editor's state belongs in `workState()` and `workSig` in `NewJob.svelte`, or it won't be autosaved or counted as a change.

## Testing

There's no automated test suite. Instead:

- **`tools/fake_plotter.py`** runs the *real* firmware files on your computer, with the pins and UART stubbed out. Point a test hub at it (README → Development). Use `--fast` for instant moves. It uses the same `firmware/fw_key.py` as the hub (making one if needed), so updates against it work; it stops at "restarting" and needs starting again by hand.
- Build the web app (`npm run build`) and check it in the browser.
- For firmware changes, the fake plotter catches logic errors but not MicroPython-only ones (see above), or RAM. Finally test on the board, while idle, ready to watch an update roll back.

## House style

- Plain, British English in comments, UI text and docs ("colour", "licence" as a noun). Comments explain *why*, often with what went wrong before; keep those.
- UI text talks to someone standing at the wall with a phone: short and concrete.
- Keep dependencies few. The firmware is standard MicroPython only, and `send.py` and `print_job.py` use only the standard library on purpose.
