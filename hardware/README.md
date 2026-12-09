# Building the plotter

Polar Plot drives a **polargraph**: a pen holder (the gondola) hangs from two belts, each wound by a stepper motor at a top corner of a board. Changing the two belt lengths moves the pen anywhere on the board, and gravity keeps the belts tight. There are no rails or frame, so it scales to whatever wall or board you have.

```
   motor A ●───────────────────────────────● motor B
            ╲                             ╱
             ╲  belt A           belt B  ╱
              ╲                         ╱
               ╲      ┌─────────┐      ╱
                ╲     │  paper  │     ╱
                 ╲    │         │    ╱
                  ╲   │         │   ╱
                   ╲  └─────────┘  ╱
                    ╲             ╱
                     ◉  gondola + pen (and the pen-lift servo)
```

## Parts

| Part | What this build uses | Notes |
|---|---|---|
| Microcontroller | **ESP32-C3** dev board (the "Super Mini" size) | Runs MicroPython; talks Wi-Fi |
| Stepper drivers | 2 × **TMC2209** step-stick modules | Set up over UART: current and microstepping are in software, so the trim pots don't matter |
| Motors | 2 × **NEMA 17**, 0.7 A per phase, 12 V (42 × 42 × 23 mm "pancake", 14 N·cm) | Anything NEMA 17 works; set `RUN_RMS_MA` to suit |
| Pulleys and belt | 2 × **GT2 20-tooth** pulleys, GT2 belt | 20T GT2 = 40 mm of belt per turn (`CORD_MM_PER_REV`) |
| Pen lift | Micro servo (SG90 class) | On GPIO 9; up/down positions are set from the hub |
| Power | **12 V, 2 A** supply | 19–24 V gives more speed (TMC2209 takes up to about 28 V) |
| Logic power | **5 V buck converter**, 2–3 A | Feeds the ESP32 and the servo |
| Capacitors | **100 µF** (or more) across the motor supply; **470 µF** at the servo | Rated at least 25 V (35 V for a 24 V supply) |
| Resistor | **1 kΩ** | For the single-wire UART |
| Gondola | Anything that holds a pen and hangs straight | Some weight (50–150 g) keeps the belts tight |
| Printed parts | Electronics case, gondola weight, pen holders | Optional: the files are in [`3d-prints/`](../3d-prints/README.md) |

Power use is about 5–8 W while plotting, with short peaks of 10–15 W.

## Wiring

```mermaid
flowchart LR
  PSU["12 V supply"] -->|VM| DA["TMC2209 A<br/>address 0"]
  PSU -->|VM| DB["TMC2209 B<br/>address 1"]
  PSU --> BUCK["5 V buck"]
  BUCK -->|5V pin| ESP["ESP32-C3"]
  BUCK -->|5 V| SERVO["Pen servo"]
  ESP -->|3V3 → VIO| DA
  ESP -->|3V3 → VIO| DB
  ESP -->|STEP, DIR, EN| DA
  ESP -->|STEP, DIR, EN| DB
  ESP <-->|UART, one wire| DA
  ESP <-->|UART, one wire| DB
  ESP -->|GPIO 9| SERVO
  DA --> MA["Motor A (left)"]
  DB --> MB["Motor B (right)"]
```

### ESP32-C3 pins

| GPIO | Goes to | |
|---|---|---|
| 0 | Driver A **STEP** | |
| 1 | Driver A **DIR** | |
| 3 | Driver B **STEP** | |
| 4 | Driver B **DIR** | |
| 5 | **EN** on both drivers | Low = motors on |
| 6 (TX) | through **1 kΩ** to both drivers' **PDN_UART** | |
| 7 (RX) | straight to both drivers' **PDN_UART** | The 1 kΩ sits between GPIO 6 and this node |
| 9 | Servo signal | |
| 5V | Buck converter output (5.0 V) | |
| 3V3 | Both drivers' **VIO** | The board's regulator; never put 5 V here |
| GND | Common ground: supply, buck, drivers, servo | |

The pin numbers are at the top of [`firmware/agent.py`](../firmware/agent.py) if yours differ.

### Each TMC2209

| Pin | Driver A | Driver B |
|---|---|---|
| VM / GND (motor side) | 12 V and ground, with the 100 µF capacitor across them | same |
| VIO / GND (logic side) | ESP32 3V3 and ground | same |
| MS1 | GND | **3V3** |
| MS2 | GND | GND |
| PDN_UART | the shared UART node | the shared UART node |
| STEP / DIR / EN | GPIO 0 / 1 / 5 | GPIO 3 / 4 / 5 |
| A1 A2 B1 B2 | motor A coils | motor B coils |

MS1 and MS2 give each driver its UART **address** (A = 0, B = 1); microstepping is set over UART.

### Things that matter

- **Set the buck to 5.0 V before connecting it.** Adjustable modules often ship set much higher. Its output goes to the ESP32's **5V** pin, never the 3V3 pin.
- **Keep the drivers' logic (VIO) on 3.3 V.** The ESP32-C3's pins are not 5 V tolerant, and the drivers answer on the UART at their VIO voltage.
- **Don't plug in USB while the buck is wired to the board's 5V pin**, even with the supply off, unless there's a diode (for example a 1N5819) between the buck and the 5V pin: on many C3 boards USB and the 5V pin are joined, and USB would feed back into the buck. For USB work, take the buck's wire off the 5V pin and leave the rest connected ([firmware/README.md](../firmware/README.md#first-install-usb)). Firmware updates go over Wi-Fi, so you rarely need USB.
- **Keep the capacitor across VM.** When the gondola's weight drives a motor downhill, it pushes energy back into the supply. A battery soaks that up; a mains supply can't.
- **Never plug or unplug a motor while it's powered.** It destroys TMC2209s.
- **A power cut drops the gondola,** because the motors stop holding. The hub notices the restart and asks you to check the pen position before it plots again.

## Geometry

Measure two things and set them in [`firmware/agent.py`](../firmware/agent.py):

- **`MOTOR_A`, `MOTOR_B`**: where each belt leaves its pulley, in mm from the board's top-left corner (x right, y down).
- **`BOARD_W`, `BOARD_H`**: the board's size.

Everything else is relative to those. The pen position is never assumed. After power-up, set it from the hub's Control tab (right-click the board where the pen is, "The pen is here"), or let the [resting cradle](#resting-cradle-optional) remember it.

### Where it draws well

Belt tension sets the usable area. Near the line between the motors the belts pull against each other and the tension soars; low down and far to the sides one belt goes slack. The firmware refuses moves where either belt would carry less than 0.2× or more than 5× the gondola's weight, and the hub shows that safe area on the board.

Accuracy is best about **half the motor spacing below the motors**, in the middle. As rough guides:

| Paper | Motors apart | Top of the paper below the motors |
|---|---|---|
| A4 / A3 | 550–700 mm (motors at the board's top corners) | 250–350 mm |
| A2 | about 850 mm (motors on arms wider than a 600 mm board) | 300 mm |
| A0 | 1.25–1.4 m | 250–300 mm |

Mounting the motors wider than the board, on short arms, increases the good area far more than a taller board does.

## Resting cradle (optional)

A small open-topped cup fixed to the board, for the gondola to sit in when it isn't drawing. Parked there, the plotter keeps its pen position through power cuts, and getting the position back never needs a tape measure.

- **Shape:** a cone or V that the bottom of the gondola drops into. It should centre the gondola the same way every time, to within about half a millimetre. A cup roughly 10 mm wider than the gondola's base is enough.
- **Where:** below where paper ever goes, in the middle of the board (both belts pull evenly on the way in), or low down at a side. **Not along the top:** the belts are nearly in line there, and the cup would have to hold the gondola up against them. It should be within about 20 mm of somewhere the plotter can reach, since it goes in from straight above.
- **Setting it up:** jog the gondola down until it sits in the cup with the belts just taut. Then press **Control → Cradle → The cradle is here**.
- **Parking:** **Park** (or **Park after each job**) lifts the pen and lowers the gondola into the cup. Then it pays out 5 mm more belt, so the cup carries the weight and the motors aren't holding anything. Moving or starting a job lifts it out again by itself.
- **After a power cut mid-job:** press **Release** and sit the gondola in the cup. Turn each motor's pulley by hand until its belt is just taut, then press **It's in the cradle**. That's good to about a millimetre.
- **Bonus:** a damp piece of sponge in the bottom works as a pen cap.

## Pen lift

Mount the servo on the gondola so its horn lifts the pen off the paper. The setup over USB turns the pen lift on, centred (or send `SERVO 9 1500 1500` to the plotter yourself). Then find its positions in the hub's **Control** tab, under **Tune the up and down positions**:

1. Nudge it toward the board until the nib touches and the gondola sits flat against the paper, then **Save as down**.
2. Nudge it back until the pen just clears the paper, then **Save as up**.

Keep the servo inside its travel. If it buzzes at one end, it's against its stop.

### A rolling tip for the horn

The servo lifts the pen by pushing on the board and tipping the gondola away from it. A plain ball or nub on the horn then slides across the paper on every move with the pen up, which drags the gondola and can scuff the paper. [`3d-prints/pen-lift/`](../3d-prints/pen-lift/) has a horn with a tiny ball caster on the end instead: an 8 mm steel ball sits on four 3 mm balls, so it rolls in any direction.

- **You need:** an 8 mm steel ball (a bearing ball), four 3 mm steel balls, two M2 × 10 pan-head screws, and a little grease.
- **Printing:** no supports. Print the horn with its hub on the bed and the cap with its flat face on the bed. Use 100% infill or at least 4 walls, so the screw holes and the thin rim at the front stay strong. The horn's spline bore is the same as on the original printed horn; if it's loose or tight on your servo, scale it by a percent or two.
- **Assembly:** put a smear of grease in each small pocket and sit a 3 mm ball in each. Drop the 8 mm ball into the horn, press the cap on so its top 3 mm ball sits against the big one, and screw the cap down. The big ball should turn freely in every direction, with about half a millimetre of play.
- **Fitting:** the ball's centre is 15.8 mm from the servo's axis, the same reach as the original ball horn, and its tip is 19.8 mm out (about a millimetre shorter). The caster stands 14 mm tall on the side of the horn away from the servo. Set the horn on the spline so that it points straight at the board when the pen is up: the caster rolls properly for pushes up to 30° off that line, and beyond that its housing would touch the board.
- **Then retune** the up and down positions as above, since the tip sits in a slightly different place.

