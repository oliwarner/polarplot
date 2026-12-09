# Polar Plot hub: design notes

## Why

Today every client talks straight to the ESP32. The desktop GUI streams G-code itself, so a
plot dies if the laptop sleeps or the GUI closes, only one client can sensibly drive the
plotter at a time, and the image-to-G-code tools only exist inside the Tk app.

The hub is a background service on the desktop that becomes the plotter's only client. It
holds the connection, spools jobs, keeps a queue that only moves when you say so, and serves a
web version of the client. That client covers jogging, image processing, preview and the queue.
Anything else (scripts, the Tk GUI, a phone) talks to the hub, never to the ESP32.

```
 browser / phone ──┐
 desktop GUI ──────┼── HTTP + WebSocket ──► hub (desktop, always on) ── TCP 2323 ──► ESP32 plotter
 scripts / curl ───┘                        spool · queue · image→G-code · preview
```

## Stack: stay with Python

Python it is: FastAPI + uvicorn (asyncio), run as a `systemd --user` service.

Why not start afresh in another language? The parts that are expensive to rewrite are already
Python and already work:

- `img2gcode.py`: OpenCV image processing, six drawing modes.
- `plotmodel.py`: the time model behind the preview scrubber, plus the safe-area rule.
- The plotter protocol and flow control, from the original Tk desktop client.

Moving to Go, Rust or Node would mean porting the OpenCV pipeline for no gain. FastAPI also
generates the API docs (`/docs`) for free.

**Web client.** Svelte 5 + Vite, built into `hub/static/` and served by the hub. Previews draw
in a `<canvas>` from path data, so zoom and scrubbing are client-side.

## Components

1. **Plotter link.** One supervisor owns the connections to the ESP32: a command link, a stream
   link and a status poll at 4 Hz.
   - It reconnects with backoff, keeps the last status, and pushes changes to all clients over
     a WebSocket.
   - It's the only place that knows the wire protocol.
2. **Job store.** Jobs are folders under `~/.local/share/polarplot/jobs/<id>/` holding
   `job.json`, `program.gcode`, the source image if there is one, and a preview.
   - SQLite isn't needed at this size.
   - `job.json` holds: name, source type (G-code upload / image), generation parameters,
     placement (paper size and position, drawing offset), bounding box, length, time
     estimate, state, lines done, and a log.
3. **Queue, advanced by hand.** A job moves `draft → queued → printing → done`, or `failed` or
   `cancelled`.
   - The hub never starts a job by itself. You press **Start** on the job at the head of the
     queue after changing the paper.
   - Before starting, the hub re-checks: plotter connected and idle, pen position known, the
     drawing inside the safe area for the current motor positions, and paper placement
     confirmed.
   - You can reorder, edit placement, duplicate, or send a job back to draft.
4. **Spooler.** Streams the active job to the ESP32.
   - It keeps the ESP's 40-line queue topped up and tracks progress from the plotter's
     `completed` count.
   - Pause, resume and stop map to the firmware's `PAUSE` / `RESUME` / `STOP` + `LIFT UP`.
   - Progress is saved every few seconds. If the hub or plotter drops mid-job, the job becomes
     **interrupted at line N**. You can resume from line N after confirming the pen position;
     the hub travels there with the pen up. It is never resumed automatically.
5. **Image pipeline.** `img2gcode` runs in a process pool so the server stays responsive.
   - Endpoints: upload or paste an image, set mode and parameters, fit to paper, generate.
   - Generation returns simplified polylines plus the time model for the browser preview, and
     saves the job as a draft.
6. **Manual control.** Jog, go to (board or paper coordinates), set the pen position, paper
   corner = pen, pen up/down, trace bounds. These are refused while a job is printing, except
   pause and stop.
7. **Settings.** Board size, paper presets, default placement, plotter address, speeds. Motor
   positions are read from the plotter.
8. **API.**
   - REST: `/api/jobs`, `/api/queue`, `/api/plotter/...`, `/api/settings`.
   - WebSocket: `/ws` for status, progress and log.
   - Optional later: a raw TCP port that speaks the plotter's line protocol, so `send.py` or
     another tool can submit G-code as a job without knowing about the hub.

## Web client (served by the hub at `http://<desktop>:8080/`)

- **Plotter:** live board view (motors, safe area, paper, pen), jog pad, go to, set pen and
  paper, pen up/down, status and log.
- **New job:** upload, paste or drop an image, or upload G-code. Then pick a mode with only the
  relevant options, fit to paper, generate, and use the preview scrubber. Save to drafts or
  queue it.
- **Queue:** jobs with thumbnails, time estimates and state. Start (head of queue only), pause,
  stop, resume interrupted, reorder.
- Phone-friendly layout, since you'll often be standing at the board.

## What happens to the existing code

- `img2gcode.py` and `plotmodel.py` are shared by the hub unchanged, apart from splitting the
  cv2 renderer from the time model.
- The Tk desktop client: freeze it now, and retire it once the web client matches it. (Done: it is
  no longer part of the project.)
- **Firmware:** no changes needed to start. Maybe later: a `HELLO` that returns the firmware
  version, and an option to accept connections only from the hub.

## Status (2026-11-22)

Phases 1 to 4 are built and tested end to end against the fake plotter. That covers the service, spooler, queue, interrupted-job recovery, web control, image jobs, the G-code normaliser and `send.py`. Since then: over-the-air firmware updates with rollback, boot announcements, the pen servo, reprints and history, and the network printer (IPP Everywhere / AirPrint, which replaced "raw TCP ingest"). Also multi-pen colour jobs: pictures split into N colours (k-means in Lab; each pixel is read as an amount of one ink on white), one pen per colour plus optional extra passes such as an outline, each with its own style and width. Pen changes are `M6 T<n>` lines that the spooler turns into a stop, a park and a notification (web pages, plus an optional ntfy-style push URL). Also a resting cradle: the firmware parks the gondola in a cup with slack belts and saves a parked flag, so the position survives power cuts and a reset needs no measuring. The Tk GUI is retired. Not done from phase 5: notifications. SVG import was added later: an SVG becomes a one-page PDF (rsvg-convert) and takes the PDF route, so it keeps its exact lines.

Added 2026-11-25: a **handwriting** style (`centreline` in `img2gcode.py`): strokes are thresholded, thinned (Zhang-Suen, then every pixel that isn't needed for connectivity is removed), traced as a graph, spurs shorter than the stroke's own radius pruned, fat crossings merged, and branches paired straight through each crossing so an x or a t is drawn as it was written. In the job editor each pen ("ink") is a tab with its own full style (old jobs are migrated so they regenerate byte-identically), and a pen can draw colours picked by hand (`source: "pick"`, matched along the paper → colour line in Lab, so tints come too); whole-picture pens leave picked colours out. Generation reports which strokes belong to each pen, so the board can show one pen alone.

## Phases

1. **Skeleton.** Package layout under `hub/`, config, the plotter link with status
   cache and `/ws`, a systemd user unit, and a minimal page that shows live status. *Done when*
   the hub runs in the background, reconnects after the plotter reboots, and the page shows the
   pen moving.
2. **Spooler and queue.** Upload G-code to a job, queue it, Start / Pause / Stop, persistence,
   and interrupted-job recovery. *Done when* a job survives closing the browser, and a hub
   restart mid-job leaves it "interrupted at line N".
3. **Web control.** Jog, go to, set pen and paper, the board view, and the queue page.
4. **Image jobs.** The image pipeline API and the web job editor with preview and placement.
   This is where the Tk GUI's features arrive in the browser.
5. **Polish.** A network printer, notifications when a job finishes, SVG import, auth if needed,
   and retiring or slimming the Tk GUI.

Testing throughout reuses the fake plotter (the real `server.py` on stubbed hardware), so
every phase is tested end to end without moving the real machine.

## Decisions (2026-11-21)

1. **Always on.** The desktop runs 24/7 and lingering is already enabled, so the hub is a
   `systemd --user` service that starts at boot.
2. **No password.** The hub listens on the LAN (`0.0.0.0:8080`) with no auth.
3. **Exclusive by convention.** The hub is the plotter's client, but nothing stops other
   connections, and there are no firmware changes for this.
4. **Web client: Svelte 5 + Vite.** It's efficient and fast, and the build step gives a small
   deployment. `npm run build` writes into `hub/static/`, which the hub serves. Node is only
   needed to build, not to run.
5. **Pen lift.** The servo is going in now, so the firmware's `SERVO`/`M3`/`M5` support will be
   used from the start.

Changed 2026-11-25 (later): **New job** only says what paper the job is for (size, and thickness for a box canvas) and where the drawing sits on it; **where the paper is stuck on the board is set in the Start panel** (Queue), with "Corner = pen position" and the reach checks. Speeds are global (Settings), and a pen may set its own drawing speed. Pens have a kind (`PEN_TYPES` in `hub/config.py`: biro, fineliner, felt tip, alcohol marker) giving nib width and bleed; the line a pen leaves is nib + bleed × √(30 / speed in mm/s), clamped to 0.5–2×, and hatch spacing and the preview follow that. The hub remembers the first pen of the last image job (`last_pen` in settings) and new jobs start with it. **Paper thickness** is set when the job is started (Start panel), like the paper's place on the board, and is 0 (paper) unless said otherwise; a Custom paper in New job can give one, which the Start panel starts from. It isn't remembered between jobs. The firmware's belt maths is flat, so for a surface dz in front of the board the spooler moves every point to where flat belt lengths equal the real √(flat² + dz²) (`geometry.lift`); this assumes the belts leave the motors level with the board. 20 mm shifts points up to 1.5 mm near the top of this board, and 40 mm up to 6 mm.

Changed 2026-11-25 (tidy-up): **Queue is the first tab** and holds the new-job form at the top (drop or paste an image or G-code, or start a **Blank page**, and pick the paper); once something is loaded the queue list hides until it's saved or cancelled. There's no "Split into colours" any more: a pen can draw "a colour of the picture", and the picture is split into as many colours as there are such pens (they take them in tab order). A pen's nib, bleed and speed are only shown for "Other"; the named kinds set them.

**Blank-page drawings** (`hub/drawing.py`, `web/src/lib/Draw.svelte`): lines, rectangles, ellipses, freehand lines and text, drawn and moved on the board (Board.svelte, while `ui.draw` is set). Text uses single-stroke fonts in `hub/fonts/` (Hershey Sans, Script and Serif, and EMS Readability, as SVG fonts from Evil Mad Scientist; their credits and licences are in the files and `OFL.txt`). The hub turns the document into strokes (`POST /api/draw`) and returns each shape's bounding box for picking. A drawing is a job with `source: {"type": "drawing", "doc": ...}`, so Edit reopens it in the drawing editor.

**9-point calibration** (Settings; `hub/calibration.py`, which uses the fit in `tools/calibrate.py`): the plotter draws a cross at a 3 × 3 grid, goes back to the first point to check for lost steps, you type in where each cross really is, and the fit's motor positions and steps/mm are applied with MOTORS, SCALE, PEN (worked out from the step counts) and SAVE. Tested end to end against the fake plotter: a deliberately wrong geometry (up to 9.9 mm off) came back to 0.55 mm worst with 0.3 mm of simulated measuring noise.

**The cradle** is now opt-in (Settings → Cradle, `cradle.enabled`): until it's on, the Control tab doesn't show it and jobs never park.

Added 2026-11-25 (lettering): **fonts** come in two kinds (`hub/drawing.py` FONTS). Single-stroke: Hershey Sans, Serif, Script, Gothic English, and EMS Readability, Tech, Felix and Allure (SVG fonts, from Inkscape's Evil Mad Scientist set). Outline (TrueType, Google Fonts, OFL, read with fontTools): Bebas Neue and Anton (display), Alfa Slab One, Lobster and Kaushan Script (signwriting), Pacifico, Dancing Script and Great Vibes (script). Every licence is in `hub/fonts/` next to its font. **Every shape has a mode**: line (as written, or the outline), filled in (rows packed at the pen's line, kept half a line inside the edge), hatched, or single line (outline lettering traced down the middle of each stroke with the handwriting tracer), and a thickness that paints lines, edges and single-stroke letters as a band. Areas are worked out on a raster at 5-20 px/mm with TrueType's non-zero winding, so holes stay open and joined-up script letters fill properly. The lettering panel suggests a pen: a tenth of the letter height for single-stroke print, and for "single line" the measured thickness of the letters.

**Drawing on pictures**: an image job can have `params.drawing` ({shapes, pen}, in the picture's own mm, so they move with it); the pipeline draws it last as its own pen pass. The board's drawing toolbar and the shape panel (`DrawLayer.svelte`) are the same for blank pages and pictures.

Added 2026-11-25 (text layout): outline fonts are laid out by **HarfBuzz** (`uharfbuzz`): kerning, ligatures, the script fonts' joined forms (`calt`), and accents, plus the extras each font has (stylistic sets, alternates, extra ligatures, small capitals), offered only when they change Latin letters and listed with the letters they change. The single-stroke fonts have no kerning data, so print ones are **kerned by shape** (`stroke_kern`): each letter's ink is measured in 24 horizontal bands, a pair with a big hole (To, AV, LT, P.) is closed up towards the font's usual gap, a pair that would touch is opened, and the joined-up single-stroke scripts (Script, Allure) are left alone. Text shapes also take `kern`, `track` (letter spacing, mm), `leading` (line spacing, × letter height) and `features`.

Outline lettering in "line" mode is drawn as the **merged outline** of each text shape: the letters are rasterised as one shape (24 px/mm, non-zero winding, so holes stay open), and only that shape's edges are traced and smoothed, so overlapping strokes and joined script letters have no lines through them.

Added 2026-11-25 (PDFs in the editor): a PDF dropped on the new-job form is stored (`data/pdfs/`); with several pages you pick one from thumbnails. The page becomes a picture job (rendered by pdftoppm, colour, about 1200 px) on paper its own size at 1:1, and its vector paths (pdftocairo → SVG → svgelements, with each path's colour) are kept next to the image as `<image>.vec.json` (copied into the job with the picture). A pen can draw **"the PDF's own lines"** (`source: "vector"`), exact, optionally only some colours; they go through the same trim, quarter turns, stretch and fit as the picture (`pipeline.place_vector`; checked to within 0.1 mm of the render in every combination). A page that's all lines starts with that pen; a page with photos starts as a picture, where every style works (Handwriting on a text page gives single-line text).

Added 2026-11-26 (sources): a picture job keeps **where it came from** next to its working image, `<image>.src.json` ({kind: image | pdf, file, name, page, pages}), and **the original file**: an uploaded image untouched in `data/originals/` (the working copy is cut down to 1200 px), or the whole PDF. Both are copied into the job's folder with the picture (`original-…`), so a job can always be reprocessed from its source, and a PDF job can switch to another page of the same PDF (Edit → "another page…"). The editor reopens a job with everything the hub knows about its picture (it used to drop the PDF fields, which hid "the PDF's own lines"). Nothing is regenerated from G-code: Edit always regenerates from the source and the saved settings; only Reprint and Duplicate copy G-code.

Changed 2026-11-26 (placement): a picture's size and place on its paper work like CSS background-size and background-position, saved with the job: **Size** original (a PDF page's real size) | fit | cover | stretch | custom (width × height, shape kept unless unlocked), **Position** left | centre | right and top | centre | bottom, or custom (x, y; dragging it on the board makes it custom), and a **margin** kept from the paper's edges. Cover crops for real: the pipeline cuts the turned picture to `params.crop` (fractions), and a PDF's own lines are clipped to the same edges (`pipeline.clip_rect`). Size and position are worked out again whenever the paper, margin, turn or trim changes; the width, height and x/y boxes only show for Custom. Jobs from before keep exactly their size and place (they open as Custom).

Added 2026-11-26 (pen presets): pens are **presets** (`hub/config.py` PEN_TYPES and pen_presets()): built-in kinds with sane defaults (biro, fineliner, gel pen, felt tip, alcohol marker, paint marker), which can be changed and reset, plus the user's own brands, each based on a kind (settings `pen_presets`; Settings → Pens; `/api/pens`). A preset is an ink profile: nib width, bleed, speed, blot on landing, gap between lines, whether lines may cross, one-way rows, drying time, usual colour. Before generating, the hub puts each named pen's current profile on it (`with_profiles`), so editing a preset changes every job that uses it the next time it's generated, and the pipeline follows it: spacing widened to line + gap, a single hatch layer when lines mustn't cross, paths never reversed and fuzz rows not joined for one-way pens, and hatch and fill rows interleaved (alternate rows first) when the ink needs drying time. The preview draws the landing blots. Inks without a profile (jobs from before) draw exactly as they did.

Added 2026-11-26 (pen test card, `hub/testcard.py`): from a pen's editor, "Print a test card" queues an A5 landscape job drawn with that pen as saved: **1 speed** (the same wave at 10-75 mm/s; cards printed before 2026-12-10 say 600-4500, in mm/min), **2 landing** (taps held down 0-2 s), **3 heaviness** (patches A-F from 4 line widths apart down to lines touching), **4 laying** (the same density back and forth, one way, crossed, alternate rows). The card carries only short labels, sized and spaced for the pen's line (a fat pen can't write small; the layout shrinks to fit the sheet); the editor holds the reading guide, with a button for each mark that sets the value it stands for (speed, blot, gap, one way, crossing, drying time). `GET /api/pens/{key}/testcard` gives what each mark stands for.

Added 2026-11-26 (paper types): `MEDIA` in `hub/config.py` (printer paper 80 gsm, cartridge, card, glossy/coated, cardboard, primed canvas, cotton/watercolour, tracing/vellum), each with a bleed factor and a drying factor relative to 80 gsm printer paper, which is what pens are measured on (the test card is marked for it). It's chosen **when printing** (Start panel, `paper.media`, default printer paper): changing it makes the job's drawing again (`POST /api/jobs/{id}/media`, from the picture or drawing; G-code jobs stay as they are) with the pen's bleed and landing blot scaled by the bleed factor and its drying time by the drying factor (the factors travel in `params.media` / `doc.media` with each generation, never into saved settings). Each pen preset lists the paper types it **suits** (`papers`, empty = any; defaults per kind); printing on another shows a caution in the Start panel (glossy + wet ink: may bead or smear; rough + fine nib: may skip), but doesn't stop it.

Added 2026-11-26 (pen order): pen presets say whether a pen is **wet** (felt tip, gel, markers) and **solvent-based** (alcohol and paint markers). After every preview the hub checks where pens' ink lands on other pens' ink (`geometry.pen_overlaps`: each pen's strokes at its real line width on a 2 px/mm raster, compared in drawing order) and warns (`order_cautions`) at design time, under the preview, and again in the Start panel: a solvent pen over any other pen's lines lifts and smears them (with a "Swap the order" fix that moves it before the other pen); a wet pen over another wet, water-based pen's lines can bleed into them. Ink pens crossing each other, and anything drawn over a solvent pen, are fine. Pen tabs can be dragged into a new order, and each pen has "← earlier" / "later →" buttons for touch.

Added 2026-11-26 (exact colours): a PDF page now also keeps its **fills** (every filled shape, in paint order, white included, with its exact colour; `documents.svg_page`), so a pen picking one of the PDF's colours takes exactly the areas whose top-most fill is that colour (`pipeline.fill_map`, followed through trim, quarter turns and crop like the picture), with nothing near-but-not-quite. The picker offers the PDF's own colours, snaps a loupe pick that's all but one of them, and offers the nearest real colour for a picked one that isn't. For other pictures there's an **Exact colour** switch (that colour within the tolerance, not its tints; tolerance down to 0), for colours that are tints of each other.

Added 2026-11-26 (colouring in, `img2gcode.fill_paths`): three styles for flat areas (a picked colour): **neat** (rows packed at the pen's line, joined back and forth within each patch, plus one pass round the inside of the edge), **following the shape** (rings stepping inward from the edge, joined into spirals: few pen landings) and **scrubbed** (a loose back-and-forth scribble with a little wobble that runs over the edge). Each pen chooses its **edge**: inside the line (half a line in; the usual for neat and rings), on it, or over it by some mm (the usual for scrubbing). Parts too narrow for the pen get **one line down the middle** (or are left out). The pen's rules still apply (a wet pen's neat rows are laid alternately, so they can't be joined). Any pen can be **kept to an area**: a box drawn on the board (`ink.area`, the job's mm), inside or outside it; picture styles are masked to it and a PDF's own lines are cut to it. The PDF fill map is checked against the page as rendered, so fills that don't actually show (clipped or transparent in the PDF) don't hide what's under them. Each pen's stats count **pen landings**. Scrubbing **joins nearby patches** (`ink.join`, mm; default twice the pen's line, at least 3 mm): patches closer than that are closed into one and scrubbed with one continuous scribble (within a patch the pen always carries on into the next row), so neighbouring letters aren't each scrubbed over the other's edge.


Changed 2026-11-28 (colouring in, finely and in order): neat and following-the-shape colouring now work **each patch (letter, box) on its own, finely**: at least four pixels to the pen's line (up to 12× the picture), so the edge is followed closer than the pen is wide (the picture itself is often coarser than the pen: an A2 page at about 0.5 mm a pixel). For a PDF's colours, each patch is worked out again from the page (`pipeline.FineFills`): its fills drawn at that scale, and kept only where the page, rendered that finely (pdftocairo, just that bit of the page; renders are cached for previews), really shows the colour, so an outline drawn over a fill's edge that's thinner than a pixel of the picture is left out instead of coloured over. Other pictures are enlarged smoothly. Neat rows are joined into back-and-forth chains a row at a time (`_zigzag`): a row carries on into the one below when the turn stays on the colour, and where rows split round a gap or meet again new chains start, so each part of a letter is filled in one go; unless the pen has its own angle, each patch's rows go at whichever of four angles fills it in the fewest strokes. Each patch is finished before the next (its pieces nearest-first, pen down across short steps on the colour), and patches are visited in a short tour (nearest first, then 2-opt and or-opt). Scribbles are toured the same way. On the Family Tree page's teal: 939 → 100 strokes, 3.8 → 2.2 m of travel, and ink off the colour (against a fine render) 42% → 4% of the pen's footprint, which is the anti-aliased edge. Also fixed: picture styles put pixel i at i, not its centre i + ½, so they sat half a pixel up and left of a PDF's own lines; and fill maps are drawn at pixel centres with the render's own dpi.

Added 2026-11-28 (test a part): any job can make a **test part** (Queue → the job → **Test a part**, then drag a box on the board): a new job of just what the whole draws in that box (`POST /api/jobs/{id}/part`, `gcode.clip_text`). It's cut from the job's program as it stands, not made again, so it's exactly the whole's lines, detail, pens, speeds and order there; lines leaving the box lift at its edge, and pen changes are kept only for pens that draw in it. It goes on Custom paper the box's size, on the board where that part of the whole would be (so the plotter's geometry is the same too), with the whole's paper type and thickness. Its source is `{type: "part", of, rect, whole}`: changing its paper type makes the whole again from its source and cuts it again; a part of a part is a part of the whole. Editing one is like a G-code job (paper, placement, pens). Boxes drawn on the board say who they're for (`ui.areaPick.for`: "ink" or "part").

Added 2026-11-29 (infill for a PDF's own lines): a pen drawing "the PDF's own lines" can also **fill** the PDF's filled shapes (`ink.infill = {pattern, pct}`; pattern `lines` (back and forth), `grid` (crossed) or `concentric` (following the shape); pct like a 3D printer's: 100% is solid). The shapes are the fills in the pen's colours (all but white if it has none), from the fill map, worked finely like neat colouring in (`FineFills` with `seen=False`: the shapes themselves, since the pen draws their outline), each shape filled up to 0.8 of a line inside its edge so the infill meets the outline, rows spaced line × 0.85 / pct (twice that each way for a grid), no edge pass and no lines down thin parts (the outline covers those). Infill is drawn before the outlines. Left off (none), jobs are as before.

Added 2026-12-02 (firmware): the plotter reports why it last started (`STATUS.started`: power-on or brown-out, watchdog, crash, or a restart it made on purpose, which it notes in `reset_note.txt` first because MicroPython reports those the same as a crash), its uptime and how often `main.py` has restarted the server, plus free heap (`mem_free`), and the hub logs each restart with its reason (`/api/firmware` → `restarts`). Over-the-air updates are now sent precompiled (`.mpy`, mpy-cross 1.29, matched against `STATUS.mpy`): free heap at idle went from 43 KB to 100 KB. See firmware/README.md.

Added 2026-12-09 (speed test, `hub/calibration.py`): the drivers hand over from stealthChop to spreadCycle above 40 mm/s (`CHOP`), and the firmware's caps went up to 150 mm/s and 12000 steps/s, so how fast a plotter can go is now found by measuring rather than set as a constant. Settings → Calibration → **Speed test** draws one short vertical line per speed (40 mm/s up to the firmware's `STATUS.max_speed`), left to right across the middle of the calibration grid: the top half, then 2 laps of long legs between the grid's corners at that speed, then back slowly for the bottom half. Step counts can't show slipping (they count steps sent), but ink can: a straight line is clean, a jog or gap is lost steps. Each speed is also timed against a trapezoid model at the planner's 300 mm/s²; much slower than that means the step loop or Wi-Fi never let it reach the speed. Picking the fastest straight line sets the travel speed and `settings.speed_limit` (`POST /api/calibration/speedpick`); pens' drawing speeds are left alone.

Changed 2026-12-10 (speeds in mm/s): every speed the hub keeps, shows or takes is in **mm/s**, as calibration and jogging already were: settings `speeds` {draw, travel} (was `feeds`, mm/min), a pen's `speed` (was `feed`), an image job's params `speed` and `travel_speed` (were `feed` and `travel`). Only G-code is in mm/min, because that is what G-code's F means: the hub turns mm/s into F when it writes a program (`config.gcode_f`, `img2gcode.program_ops`), and the firmware's protocol is unchanged. Old values are converted where they're kept, to the same real speed (÷ 60, to 2 decimals): `hub.json` when the hub starts, each job when the job store loads, each autosave when it's opened (`config.migrate_speeds`). The hub also converts `feed`/`feeds` sent by a page loaded before the change.
