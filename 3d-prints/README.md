# 3D-printed parts

The printed parts from the plotter this project was built on. They're optional: anything that does the same job works (see [the hardware guide](../hardware/README.md)).

| File | What it is | Size (mm) |
|---|---|---|
| [`plotter-box.stl`](plotter-box.stl) | The case for the electronics (ESP32-C3, the two TMC2209 drivers and the buck converter) | 94 × 57 × 37 |
| [`plotter-m10-weight.stl`](plotter-m10-weight.stl) | The weight that hangs below the gondola to keep the belts tight (it takes M10 hardware) | 15 × 15 × 45 |
| [`pen-holders/`](pen-holders) | Pen holders for the gondola, one per pen type: | |
| | `plotter-pen-collet.sc`: a collet-style holder | |
| | `plotter-pen-bic-4way.sc`: a Bic 4-colour pen | |
| | `plotter-pen-crayola.sc`: a Crayola marker | |
| | `plotter-pen-crelando.sc`: a Crelando pen | |
| | `plotter-pen-staedtler-triplus.sc`: a Staedtler Triplus fineliner | |
| | `plotter-pen-uniball-super-ink.sc`: a Uni-ball Super Ink pen | |

The STL files are ready to slice. The pen holders are SolidCraft source files (`.sc`, all in mm), so you can change them to fit your own pens; export an STL from SolidCraft to print one.

Print settings for these parts weren't recorded.

These files are covered by the project's licence, [GPL-3.0](../LICENSE).
