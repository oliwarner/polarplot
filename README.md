<p align="center"><img src="web/public/logo-full.svg" width="220" alt="Polar Plot"></p>

<h1 align="center">Polar Plot</h1>

<p align="center">A wall plotter you can print to.<br>
Two stepper motors, two belts, a pen, an ESP32 and a web app that turns pictures, PDFs and G-code into drawings.</p>

<p align="center">
<a href="LICENSE"><img src="https://img.shields.io/badge/licence-GPL--3.0-blue" alt="Licence: GPL-3.0"></a>
<img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
<img src="https://img.shields.io/badge/firmware-MicroPython%20on%20ESP32--C3-green" alt="MicroPython on ESP32-C3">
</p>

<p align="center"><img src="docs/images/printing.png" alt="The Polar Plot web app, drawing a still life" width="900"></p>

Polar Plot is the software for a **polargraph**: a pen hangs from two belts, a motor at each top corner of a board winds them in and out, and the pen draws anywhere in between. It's three pieces:

- **Firmware** for an ESP32-C3 (MicroPython). It takes G-code over Wi-Fi, plans smooth motion, lifts the pen with a servo, and updates itself over the air, rolling a bad update back on its own.
- **The hub**, a small always-on service on any Linux computer on your network. It keeps the job queue, turns images and documents into lines, feeds the plotter, and serves the web app.
- **The web app**, for your phone or desktop. Make and queue jobs, watch them draw live, and drive the plotter.

## Features

### Making drawings

- **Pictures to plots.** Drop in an image and choose a style: hatch, contour, hatch + contour, halftone, linear or radial fuzz, handwriting, or one line. Rotate it, fit it, and drag it into place on the paper, with a live preview of every line.
- **Handwriting and line art.** Notes, signatures and sketches are drawn as one line down the middle of each stroke, the way they were written, instead of being outlined or filled in. The editor measures the strokes and tells you how wide they are at the size you're plotting, so you can pick a pen to match.
- **PDFs and SVGs.** Drop one in (and for a PDF, pick a page). It plots its own exact lines (all of them, or only some colours) at its real size, or in any of the picture styles. SVGs from Inkscape, vpype, Illustrator or your own scripts keep their size, colours, curves and text.
- **Draw and letter.** On a blank page or over a picture: lines, rectangles, circles, freehand and lettering, with a toolbar on the board. Single-stroke fonts write each letter as one line. Display, signwriting and script fonts can be outlined, filled in, hatched or traced as a single line, and it suggests a pen for the letter size.
- **Colour, with as many pens as you like.** Each pen gets its own tab with its own style, width and colour. A pen draws the whole picture, one colour of it (split the picture into any number of colours), or colours you pick by clicking the picture or its palette. The preview shows every pen in its own colour at its real width, and **Show only this pen** isolates one.
- **G-code too.** Drop in a file from Inkscape, vpype or anything else. Arcs, Z-axis pen moves, inches and relative moves are all handled, and `M6 T<n>` tool changes become pen changes.

### Pens and ink

- **Pen presets.** Biro, fineliner, felt tip, alcohol marker, plus your own pens by brand and model. Each one is an ink profile: nib width, how much the ink bleeds when the pen moves slowly, the blot it leaves where it lands, the gap it needs between lines, whether its lines may cross, which way to lay rows, and how long it takes to dry. Every job that uses the pen follows its preset.
- **A test card for each pen.** Plot one A5 sheet that tries the pen at six speeds, with different landing times, line spacings and ways of laying lines. Read the results back in and the preset is set from what's on the paper.
- **One line.** The whole picture as a single line that never lifts off the paper ("TSP art"): it winds tightly where the picture is dark and loosely where it's light, without ever crossing itself. **Line spacing in the dark** sets how close it packs. **One line with lifts** is the same, but lifts the pen instead of drawing a long line across blank paper, so separate parts (a player and the ball) are each one line.
- **Cut out the subject.** One tick in the Picture section finds what a photo is of (a person, a pet, a bike) and leaves the background out, so the drawing is only of that. It uses [U²-Net](https://github.com/xuebinqin/U-2-Net) (Apache-2.0) through OpenCV, so nothing extra is installed; the first time, the hub downloads its 176 MB model into its data folder (or run `python -m hub.cutout fetch` beforehand).
- **Pen changes that wait for you.** The plotter stops at each pen change and says which pen it wants, on every open page and on your phone through [ntfy](https://ntfy.sh) if you set it up. If you have a cradle, it waits there while you swap.

### Printing and sending jobs

- **Print to it from anything.** The hub shows up as a network printer called "Polar Plot" on phones, tablets and computers, with no driver needed (AirPrint, Android, Windows and Linux). Each printed page joins the queue on paper of the size you chose. PDFs keep their real lines, so text plots as crisp strokes.
- **Scripts and the API.** `send.py` queues a G-code file, `curl` can send anything the printer accepts, and the whole HTTP API is described at `/docs`.

### Running jobs

- **A queue that waits for you.** Nothing starts by itself, because someone has to put the paper up. Pause, stop, and resume from any line. Everything printed is kept in History, ready to reprint.
- **Live view.** Every open browser shows the drawing appear line by line. The time remaining learns from how fast the plotter is really going, and a scrubber replays any job, sped up, to show where the pen will be when.
- **Safe with power cuts and restarts.** The plotter announces itself when it boots, the hub notices the restart and asks you to check the pen, and interrupted jobs resume where they stopped.

### Setting up the machine

- **No tape measure.** Right-click (or long-press) the board where the pen is and choose **The pen is here**. Set the paper corner from the pen position. The safe area, where the belts stay usefully tight, is drawn on the board, and jobs outside it are refused.
- **Recover after a power cut.** When the plotter has lost track of the pen, a **Recover** tab opens by itself. Drive the belts directly (no position needed, no safety limits) to a target mark you set up once on the board, and press **It's at the target**: nothing to measure or type.
- **Calibration.** A 9-point cycle in Settings: the plotter draws crosses, you measure them, and it corrects its motor positions and belt scale. A speed test then draws a line per speed, half before and half after a hard workout across the board, so you can see the fastest speed that loses no steps.
- **Pen lift tuning.** Nudge the servo a degree at a time from the Control tab to find where the nib touches and where it clears, then save the up and down positions. Each pen preset can add extra lift.
- **A cradle to come home to.** Optionally, add a cup on the board for the gondola to park in, after each job if you like. While parked, the position survives power cuts. If it's ever lost, sit the gondola in the cup and press a button, with nothing to measure. See [the hardware guide](hardware/README.md#resting-cradle-optional).
- **Box canvases.** Give the paper a thickness and the belt lengths are corrected for a surface standing off the board.
- **Plugged the motors in backwards?** Tick **Left and right motors swapped** in the Control tab (or send `SWAP ON`) instead of rewiring. The setting is saved on the plotter.

### Firmware

- **Smooth motion over Wi-Fi.** A 40-line look-ahead planner keeps curves flowing while the hub spools each job a few lines ahead of the pen. The TMC2209 drivers are set up in software over UART: current, microstepping, and quiet stealthChop that hands over to spreadCycle for fast moves.
- **Updates over the air, with rollback.** One button in Settings sends new firmware, precompiled to MicroPython bytecode where the board supports it. If the new build crashes, fails to start, or doesn't check in within 90 s, the board puts the old files back and restarts.
- **Plain-text protocol.** One command per line on TCP port 2323, so you can drive it with `nc` while debugging. See [firmware/README.md](firmware/README.md#protocol).

<table>
<tr>
<td width="50%"><img src="docs/images/new-job.png" alt="Making a job from a picture"><br><sub><b>New job:</b> a picture, a style, and its place on the paper</sub></td>
<td width="50%"><img src="docs/images/queue.png" alt="The queue"><br><sub><b>Queue:</b> jobs wait for you to press Start. Printed pages, drafts and history</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/images/control.png" alt="Manual control"><br><sub><b>Control:</b> right-click or long-press the board to set the pen or move there</sub></td>
<td width="50%" align="center"><img src="docs/images/phone.png" alt="On a phone" width="260"><br><sub><b>On a phone,</b> standing at the wall</sub></td>
</tr>
</table>

## Getting started

You'll need the plotter itself (see **[the hardware guide](hardware/README.md)** for parts and wiring), and an always-on Linux computer for the hub, such as a desktop, a home server or a Raspberry Pi.

### 1. Install the hub

On Debian, Ubuntu or Raspberry Pi OS (64-bit), download `polarplot_<version>_amd64.deb` (`_arm64` for a Raspberry Pi) from [the latest release](https://github.com/oliwarner/polarplot/releases/latest), then:

```sh
sudo apt install ./polarplot_*.deb       # brings its own Python: nothing else to install
polarplot service                        # runs the hub now and from boot: http://localhost:8080/
```

On other distributions (Fedora, Arch, openSUSE...), download `polarplot-<version>-linux-x86_64.tar.gz` (`aarch64` for a Pi) instead, unpack it and run its `./install.sh` (for you; `sudo ./install.sh --system` for everyone). It's the same, with its own Python: see its `INSTALL.md`.

Or from a checkout, to follow `main` or change the code:

```sh
git clone https://github.com/oliwarner/polarplot.git
cd polarplot
uv sync                                  # https://docs.astral.sh/uv/ ; Python 3.11+
uv run python -m hub                     # try it: http://localhost:8080/
./systemd/install.sh                     # then keep it running, from boot
```

On its first run the hub makes the plotter's **firmware-update key**, `fw_key.py`: random and unique to your hub (in `firmware/` in a checkout, gitignored; in `~/.local/share/polarplot/firmware/` when installed from the .deb). **[docs/hub-setup.md](docs/hub-setup.md)** has the rest: optional packages (for the network printer, PDFs and SVGs), the ports to open, where things are kept, and updating.

### 2. Set up the plotter

With the board on USB:

```sh
polarplot setup                                      # installed from the .deb
uv run --group flash tools/setup_plotter.py          # or, from a checkout
```

It finds the board (and asks which, if more than one is plugged in), shows its chip and MAC address before touching it, puts MicroPython on a new ESP32-C3, checks the motor drivers, gently turns each motor, sets up Wi-Fi and checks the plotter and the hub can reach each other, copies the update key over USB, installs the firmware and connects the hub. Read **[firmware/README.md](firmware/README.md#first-install-usb)** first: it says what to unplug while on USB. Later updates go over Wi-Fi from the hub.

### 3. Point it at the plotter

Open `http://<hub-computer>:8080/` and go to **Settings**. Enter the plotter's address there, unless it has already announced itself. Then:

1. **Control:** right-click the board where the pen really is, then **The pen is here**. Jog a little to check left is left; if it isn't, tick **Left and right motors swapped**.
2. **Jobs:** drop in a picture and go through the steps: **Picture** (cut out the subject if you like), **Size and position** (the paper, and drag the drawing into place), **Drawing** (pens and style), then **Print**. Your work is kept as you go, so a refresh loses nothing.
3. **Print:** put the paper up where the board shows it and press **Print**.

Or print something from your phone.

## Printing from your phone

The hub advertises a printer called **Polar Plot** using Bonjour/mDNS. Choose it in any print dialog, pick the paper size, and print. Each page becomes a job on that size of paper, waiting in the queue (or saved as a draft: see Settings → Network printer).

- **PDFs** from Android, Windows, Linux and most apps come through as vectors. Text and line art plot as real strokes, and pages with photos are hatched.
- **iPhones and iPads** send page images, so pictures are drawn with the style in Settings (by default contour for line art and hatch for photos). Change any job's style with **Edit**.

Printer discovery only works where mDNS reaches. If your phone is on a different subnet or VLAN from the hub, turn on your router's mDNS reflector (often called "mDNS repeater" or "multicast DNS"), or add the printer by address: `ipp://<hub-computer>:8631/ipp/print`.

<p align="center"><img src="docs/images/settings-printer.png" alt="Network printer settings" width="560"></p>

## Sending jobs from scripts

```sh
python3 send.py drawing.gcode --queue          # add a G-code file to the queue
python3 send.py drawing.gcode --flip-y         # for files whose Y axis points up
curl -F file=@page.pdf -F content_type=application/pdf -F media=iso_a4_210x297mm \
     http://localhost:8080/api/print           # anything the printer accepts
```

The whole API is described at `http://<hub>:8080/docs`.

## How it fits together

```
 phone / laptop ──── print (IPP) ────┐
 browser ───── HTTP + WebSocket ─────┼──►  hub  ──── TCP 2323 (G-code) ────►  plotter (ESP32-C3)
 send.py / curl ──── HTTP ───────────┘    (queue, images,         ◄── UDP 2324 "I'm here" ──
                                           PDFs, web app)
```

- The hub is the plotter's only client. It spools each job a few lines ahead of the pen, and the plotter's 40-line look-ahead keeps curves smooth over Wi-Fi.
- The plotter thinks in belt lengths, not x and y. [docs/geometry.md](docs/geometry.md) explains the conversion both ways, with diagrams.
- Coordinates are millimetres from the board's top-left (x right, y down). Each job has its own paper (size and position on the board) and its own place on that paper.
- Hub settings live in `~/.config/polarplot/hub.json`. Jobs, images and history live in `~/.local/share/polarplot/`.

## Security

Polar Plot is built for a home network. **The hub has no login**: anyone who can reach port 8080 can queue jobs, move the plotter and read its settings. Don't expose it to the internet; put it behind a VPN or an authenticating reverse proxy if you need remote access.

The plotter only accepts new firmware carrying its update key, and refuses updates entirely if it has none. The key is made randomly for each copy of the project on the hub's first run, kept in `fw_key.py` (in `firmware/` in a checkout, gitignored; in `~/.local/share/polarplot/firmware/` from the .deb; readable only by you), and copied to the board over USB at first install. The hub never sends it to browsers. To change it, see [firmware/README.md](firmware/README.md#updates-over-wi-fi).

## Project layout

| Path | |
|---|---|
| [`firmware/`](firmware/) | The ESP32-C3 MicroPython firmware, with its README and protocol reference |
| [`hardware/`](hardware/) | Parts, wiring, geometry, pen lift and the cradle |
| [`hub/`](hub/) | The hub service: `app.py` (API), `plotter.py` (connection), `spooler.py`, `jobs.py`, `gcode.py` (normaliser and timeline), `pipeline.py` (images), `drawing.py` (shapes and lettering), `documents.py` and `printer.py` (the network printer), `firmware.py` (OTA updates) |
| [`web/`](web/) | The web app source (Svelte 5 + Vite). It builds into `hub/static/`, which is committed so the hub runs without Node |
| `img2gcode.py`, `plotmodel.py` | Image → paths, and the safe-area and timing model |
| [`tools/`](tools/) | `setup_plotter.py` (first install over USB), `fake_plotter.py` (the real firmware on your computer, hardware stubbed) and calibration helpers |
| [`docs/hub-setup.md`](docs/hub-setup.md) | Installing, running, networking and updating the hub |
| [`docs/geometry.md`](docs/geometry.md) | The maths: converting between belt lengths and x, y, why lines are cut up, tension and the safe area, with diagrams |
| [`docs/design.md`](docs/design.md) | Design notes and decisions |
| [`AGENTS.md`](AGENTS.md) | A plain-language map of the code, and its quirks, for contributors and coding agents |

## Development

```sh
python3 tools/fake_plotter.py --port 2323 &                 # a plotter without the hardware
POLARPLOT_PLOTTER=127.0.0.1:2323 POLARPLOT_HTTP_PORT=8081 \
  POLARPLOT_DATA=/tmp/pp-data POLARPLOT_CONFIG=/tmp/pp-config uv run python -m hub

cd web && npm install && npm run dev                        # live-reloading web app (proxies to :8080)
npm run build                                               # writes hub/static/
```

The `POLARPLOT_*` variables let a second hub run beside your real one without touching its jobs or settings. Add `POLARPLOT_PRINTER_DNSSD=off` so a test hub's printer isn't announced on your network (or set `"printer": {"port": 18631}` in its config, since two printers can't share a port). `npm run dev` proxies to port 8080; change `web/vite.config.js` to use a test hub on another port.

The fake plotter takes as long as the real one; `--speed 5` runs it five times faster, and `--fast` makes every move instant. It uses the same `firmware/fw_key.py` as the hub (making it if needed), so updates work against it, though the fake stops at "restarting": start it again by hand.

## Licence

Polar Plot is free software under the [GNU General Public License v3.0](LICENSE) or later. You may use, study, change and share it; if you distribute a modified version, you must share its source under the same licence.

The bundled fonts in `hub/fonts/` keep their own licences. The outline fonts and the single-stroke EMS fonts are under the SIL Open Font License (`hub/fonts/outline/*-OFL.txt`, `hub/fonts/OFL.txt`). The Hershey fonts are under the Hershey fonts' own liberal licence, with its required acknowledgements inside each `Hershey*.svg`.
