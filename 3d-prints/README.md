# 3D-printed parts

The printed parts from the plotter this project was built on. They're optional: anything that does the same job works (see [the hardware guide](../hardware/README.md)).

| File | What it is | Size (mm) |
|---|---|---|
| [`plotter-box.stl`](plotter-box.stl) | The case for the electronics (ESP32-C3, the two TMC2209 drivers and the buck converter) | 94 × 57 × 37 |
| [`plotter-m10-weight.stl`](plotter-m10-weight.stl) | The weight that hangs below the gondola to keep the belts tight (it takes M10 hardware) | 15 × 15 × 45 |
| [`pen-holders/`](pen-holders) | Pen holders for the gondola, one per pen type: | |
| | [`plotter-pen-collet.step`](pen-holders/plotter-pen-collet.step): a collet-style holder | 73 × 34 × 44 |
| | [`plotter-pen-bic-4way.step`](pen-holders/plotter-pen-bic-4way.step): a Bic 4-colour pen | 29 × 29 × 83 |
| | [`plotter-pen-crayola.step`](pen-holders/plotter-pen-crayola.step): a Crayola marker | 29 × 29 × 73 |
| | [`plotter-pen-crelando.step`](pen-holders/plotter-pen-crelando.step): a Crelando pen | 29 × 29 × 25 |
| | [`plotter-pen-triplus.step`](pen-holders/plotter-pen-triplus.step): a Staedtler Triplus fineliner | 28 × 28 × 36 |
| | [`plotter-pen-uniball-super-ink.step`](pen-holders/plotter-pen-uniball-super-ink.step): a Uni-ball Super Ink pen | 29 × 29 × 25 |

The case and weight are STLs; the pen holders are STEP files (exact geometry, so they can be modified too), which PrusaSlicer, OrcaSlicer and Bambu Studio open directly. Print settings for these parts weren't recorded.

These files are covered by the project's licence, [GPL-3.0](../LICENSE).
