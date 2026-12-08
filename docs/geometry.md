# How a polargraph moves: belts to x, y and back

A polargraph has no x motor and no y motor. It has two belt lengths. Everything the plotter draws has to be translated from the flat **Cartesian** coordinates a drawing uses (x across, y down) into the pair of lengths the motors control, and back again. This page works through that maths as the firmware does it ([`firmware/agent.py`](../firmware/agent.py), class `World`, and the motion code in [`firmware/server.py`](../firmware/server.py)).

The figures are drawn by [`docs/figures.py`](figures.py) with the same formulas and the firmware's default geometry, so they're plots of the real thing, not sketches.

## The set-up

<p align="center"><img src="images/geometry-belts.svg" alt="Two motors at the top of the board, belts of length L_A and L_B meeting at the pen; the span d between the motors, the foot F of the perpendicular from the pen, the distance t from motor A to F and the height h from F to the pen" width="720"></p>

- **Coordinates** are millimetres from the board's top-left corner, with x to the right and **y down** (like a screen, and like the paper hanging on the wall).
- **Motor A** (left) is at $`A = (a_x, a_y)`$ and **motor B** (right) at $`B = (b_x, b_y)`$. These are the points where each belt leaves its pulley. They don't have to be at the same height.
- The pen hangs at $`P = (x, y)`$, below both motors.
- Belt A runs from A to P with length $`L_A`$, and belt B from B to P with length $`L_B`$.

The belts are treated as straight lines meeting at a single point. This build attaches both belts to a bearing ring around the pen, so that holds closely; designs where the belts meet off to the side of the nib need extra correction terms.

## Cartesian to belts (the easy direction)

Each belt is the straight-line distance from its motor to the pen:

```math
L_A = \sqrt{(x - a_x)^2 + (y - a_y)^2} \qquad L_B = \sqrt{(x - b_x)^2 + (y - b_y)^2}
```

The motors don't know absolute lengths, though. They only count steps. When you tell the plotter where the pen is (`PEN x y`, or **The pen is here** in the web app), it records the belt lengths at that point, $`L_{A0}`$ and $`L_{B0}`$, and resets both step counters to zero. From then on, the step count for any target is how much each belt must change:

```math
s_A = \operatorname{round}\big(k\,(L_A - L_{A0})\big) \qquad s_B = \operatorname{round}\big(k\,(L_B - L_{B0})\big)
```

Here $`k`$ is the belt scale in steps per millimetre:

```math
k = \frac{\text{full steps per rev} \times \text{microsteps}}{\text{belt per rev}} = \frac{200 \times 16}{40\ \text{mm}} = 80\ \text{steps/mm}
```

A 20-tooth GT2 pulley moves 40 mm of belt per turn, so one microstep is 0.0125 mm of belt. Calibration refines $`k`$ (this build measures 80.43) along with the motor positions. Positive steps always mean *belt out*.

## Belts to Cartesian (the interesting direction)

To show where the pen is, or to know where a move starts, the firmware has to go the other way: given $`L_A`$ and $`L_B`$, find $`(x, y)`$. The pen is where a circle of radius $`L_A`$ around A crosses a circle of radius $`L_B`$ around B.

Work along the line between the motors. Let $`d = |B - A|`$ be the motor spacing and $`\hat u = (B - A)/d`$ the unit vector from A to B. Drop a perpendicular from the pen to that line; it lands at the foot $`F`$, a distance $`t`$ from A, and the pen is a height $`h`$ from the line. Pythagoras on the two right-angled triangles gives:

```math
L_A^2 = t^2 + h^2 \qquad L_B^2 = (d - t)^2 + h^2
```

Subtract one from the other and $`h`$ cancels:

```math
L_A^2 - L_B^2 = t^2 - (d - t)^2 = 2dt - d^2
\quad\Longrightarrow\quad
t = \frac{L_A^2 - L_B^2 + d^2}{2d}, \qquad h = \sqrt{L_A^2 - t^2}
```

The pen is then $`t`$ along the motor line and $`h`$ off it. Two circles cross in two places, one above the motor line and one below. The pen hangs, so the firmware takes the solution on the y-down side:

```math
P = A + t\,\hat u + h\,\hat n, \qquad \hat n = (-u_y,\ u_x)
```

The perpendicular $`\hat n`$ points down the board when A is left of B (with y down, rotating $`\hat u`$ a quarter turn this way points downwards). If $`L_A^2 < t^2`$, the belts are too short to meet and there's no answer; the firmware treats that as an impossible position.

In code, this is `World.xy_from_lengths()`, and it runs constantly: every status report and every move starts by asking where the pen is now from the step counters.

## Why straight lines need cutting up

The mapping between belt lengths and position is **not linear**. A straight line on the board is a curve in belt-length space, and a straight line in belt-length space is a curve on the board.

<p align="center"><img src="images/geometry-belt-space.svg" alt="Left: a square on the board (solid) and, dashed, the bulging shape you get by changing both belt lengths at steady rates between its corners. Right: the same square in belt-length coordinates, where its sides are curves, and the naive path's sides are straight." width="840"></p>

Both motors run at steady rates during each move. Drive them corner to corner like that and the pen follows the dashed path on the left: the top edge of a 260 mm square bows by **15.5 mm**. That's the classic polargraph "smile".

So the firmware never sends a long line in one go. It splits every G-code move into pieces of at most `SEG_MM` = 4 mm, works out the exact belt lengths at the end of each piece, and only interpolates linearly *within* a piece. How far can a piece wander? Along a straight line at arc length $`s`$, a belt length satisfies:

```math
\frac{d^2 L}{ds^2} = \frac{\sin^2 \varphi}{L} \le \frac{1}{L}
```

Here $`\varphi`$ is the angle between the line and the belt. Linear interpolation over a piece of length $`\ell`$ is then off by at most:

```math
\delta L \le \frac{\ell^2}{8}\cdot\frac{1}{L} = \frac{(4\ \text{mm})^2}{8 \times 200\ \text{mm}} = 0.01\ \text{mm}
```

That's for a 200 mm belt, and it's less than one microstep. Shorter pieces would buy nothing, and longer ones would start to show.

Within a piece, both motors must finish together. The busier motor (the one with more steps) sets the pace, and the other's steps are spread evenly among them with an integer error accumulator. This is the same idea as Bresenham's line algorithm, in `Plotter.move()`.

## Speed

When the pen moves at speed $`v`$ in direction $`\hat m`$, each belt changes at the rate of the pen's speed along that belt:

```math
\dot L_A = v\,(\hat m \cdot \hat e_A), \qquad \hat e_A = \frac{P - A}{L_A}
```

The same holds for $`\dot L_B`$. A belt is fastest when the pen moves straight along it, and stops when the pen moves square to it. The step rate the drivers see is $`k\,\max(|\dot L_A|, |\dot L_B|) \le k\,v`$. The firmware caps that at `MAX_STEPS_S` = 8500 steps/s, so pen speed can't exceed about 105 mm/s.

Along a path, the planner looks up to 8 lines ahead. At each corner it slows to a junction speed that depends on how sharply the path turns, where $`\theta`$ is the turn angle:

```math
v_\text{corner} = v_\text{min} + (v - v_\text{min})\,\max(0, \cos\theta)^2
```

Then it makes sure the pen can always brake in time. Working backwards from the furthest line it can see, where it assumes the pen must stop, each junction is limited by $`v_j \le \sqrt{v_{j+1}^2 + 2a\,\ell_{j+1}}`$, with acceleration $`a`$ = 300 mm/s² and $`\ell`$ the line's length.

## Tension, and where the plotter can draw

The pen isn't held by rails. It hangs, so the belts are only useful while gravity keeps both of them tight. The gondola is in equilibrium when the two belt pulls and its weight $`W`$ add up to zero:

```math
T_A\,\hat a + T_B\,\hat b + \begin{pmatrix} 0 \\ W \end{pmatrix} = \mathbf 0,
\qquad \hat a = \frac{A - P}{L_A},\quad \hat b = \frac{B - P}{L_B}
```

With y pointing down, the weight is $`+W`$ in y. Measure tension in units of the gondola's weight ($`W = 1`$) and solve the 2 × 2 system by Cramer's rule:

```math
D = a_x b_y - b_x a_y, \qquad T_A = \frac{b_x}{D}, \qquad T_B = -\frac{a_x}{D}
```

Here $`a_x, a_y, b_x, b_y`$ are the components of the unit vectors $`\hat a`$ and $`\hat b`$. This is `World.tensions()`.

<p align="center"><img src="images/geometry-tension.svg" alt="The safe area, shaded, on a board 600 mm wide: a wide band below the motors, narrowing lower down. At one point the belt tensions T_A = 0.76 and T_B = 0.47 and the weight are drawn to scale." width="560"></p>

Two things go wrong at the edges:

- **Along the top**, the belts approach a straight line, $`D \to 0`$, and both tensions shoot up. To hold the gondola up, two nearly horizontal belts must pull very hard against each other. That loads the motors and stretches the belts. At (300, 100), 68 mm below the motors, each belt already carries 2.1× the weight.
- **Low down at the sides**, one belt hangs nearly straight down and does all the work, while the other carries almost nothing. A slack belt can't pull the pen anywhere, so the pen swings. At (50, 800), belt B carries only 0.06×.

The firmware refuses any target where either tension falls outside 0.2–5× the weight (`MIN_TENSION`, `MAX_TENSION`), and the hub draws the same safe area on the board. The best accuracy is in the middle, about half the motor spacing below the motors, where both belts pull at a good angle: at (300, 300) each carries 0.72×.

## Box canvases: a surface off the board

When the paper is on a box canvas standing $`\Delta z`$ in front of the board, each belt also has to reach forwards. The belt length to a point on that surface is:

```math
L = \sqrt{\text{flat}^2 + \Delta z^2}
```

The firmware's maths is flat, so the hub ([`hub/geometry.py`](../hub/geometry.py) `lift()`) feeds it a substitute target: the point on the board whose *flat* distances equal those longer lengths. That's the same circle intersection as above, with $`L_A^2`$ and $`L_B^2`$ each increased by $`\Delta z^2`$.

## Calibration

Everything above depends on five numbers: the two motor positions (four coordinates) and $`k`$. They're hard to measure to a millimetre with a ruler. The calibration cycle ([`hub/calibration.py`](../hub/calibration.py), [`tools/calibrate.py`](../tools/calibrate.py)) sends the pen to a 3 × 3 grid *without* re-declaring its position in between, so every point's step counts share one reference. You measure where each cross really landed, and a least-squares fit finds the motor positions, $`k`$ and the starting belt lengths $`L_{A0}, L_{B0}`$ that best explain the measurements. Optionally it also fits the pulley radius, which matters because the belt leaves the pulley at a tangent, so its exit point shifts as the angle changes. On this build, the fit put every point within 1–2 mm.

## Where this lives in the code

| What | Where |
|---|---|
| $`(x, y) \to (L_A, L_B)`$, steps | `World.lengths_for()`, `World.steps_for()` in `firmware/agent.py` |
| $`(L_A, L_B) \to (x, y)`$ | `World.xy_from_lengths()`, `World.pos_xy()` |
| Tensions and the safe area | `World.tensions()`, `World.inside()`; the hub's copy is in `plotmodel.py` |
| Cutting lines into 4 mm pieces, speed planning | `Machine.do_line()`, `Machine.exit_speed()` in `firmware/server.py` |
| Coordinated step pulses | `Plotter.move()` in `firmware/agent.py` |
| Box-canvas correction | `lift()` in `hub/geometry.py` |
| Calibration fit | `hub/calibration.py`, `tools/calibrate.py` |
