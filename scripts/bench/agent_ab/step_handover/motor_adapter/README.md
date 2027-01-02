# Does the motor adapter need ribs?

For the static loads below, use **2 mm flat 6061-T6** instead of the 7 mm reference.
The plate loses 43.43 g (71.4%). Motor-hole displacement rises about 26-fold but stays
below the assumed 0.05 mm limit. The calculation checks the plate, not the bolted joint.

## What changes on the machine?

Keep the motor face at Y = 0. The back face moves from Y = 7 to 2 mm. Check the
frame datum, screw engagement and bottoming before fitting the plate. The motor boss
reaches 2 mm in the nominal model. A 1.5 mm plate would leave it protruding; 2 mm
leaves no tolerance reserve. If the back must clear the boss, specify the required
gap and stock tolerance before choosing thickness.

Cut flat stock, drill the through holes with backing, deburr and inspect flatness.
No ribs are needed to meet this screen, so there is no rib machining or joining step.
The 5052-H32 alternative saves another 0.13 g, but has a lower assumed yield strength.
We kept 6061-T6. We did not solve a ribbed variant or optimize for cost.

## What was checked?

The [Pololu 1209 specifications](https://www.pololu.com/product/1209/specs) give
180 g mass and a holding torque of about 0.14 N m. This is a stationary load case,
not measured machine duty. Assume a horizontal shaft along Y and a 36 mm gravity
arm behind the mounting face. Apply −1.765197 N along Z, +63.547092 N mm about X
and +140 N mm about Y at the origin. Include plate weight separately.

The plate spans 70 × 54 mm in X and Z. The four 3.3 mm motor bores lie at
(±13, ±13) mm. Distribute forces over their walls to reproduce the specified force
and moments. Fix all translations on the four 5.5 mm frame bores at (±29, ±21) mm.
The central 23.5 mm opening is free.

For this example require maximum motor-bore displacement ≤ 0.05 mm and peak
von Mises stress ≤ half the assumed yield strength (240 MPa for 6061-T6,
160 MPa for 5052-H32). These are study inputs, not certified material values.

| Case | Alloy | Thickness (mm) | Mass (g) | C3D10 elements | Motor displacement (mm) | Peak stress (MPa) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| baseline | 6061-T6 | 7 | 60.80 | 6,648 | 0.00002543 | 0.120 |
| candidate | 6061-T6 | 2 | 17.37 | 6,231 | 0.00065179 | 0.962 |
| refined | 6061-T6 | 2 | 17.37 | 12,224 | 0.00065698 | 0.947 |
| sheet | 5052-H32 | 2 | 17.24 | 6,231 | 0.00063881 | 0.962 |

Reducing maximum mesh size from 2.3 to 1.5 mm changed motor displacement by
+0.8% and peak integration-point stress by −1.5%. The bore node counts stayed
the same. The peak lies near a fixed bore rim, so this does not establish local
stress convergence. Across all four runs the largest force and moment residual
components were below 0.000001 N and 0.00002 N mm respectively.

A 3 mm screw in a 3.3 mm bore has 0.15 mm nominal radial clearance, more than
the displacement limit. The model omits slip, preload, frame flexibility, shaft
loads, impact and fatigue. Check the joint and actual operating loads before use.

## Repeat the calculation

From this directory in the repository, use Python with NumPy, Gmsh 4.15.2 and
CalculiX 2.24. Each case needs a fresh output directory.

```sh
python replay.py out --case refined
(cd out && ccx plate)
python replay.py out --post
```

The script generates a solver input, not a CAD file. It checks reaction balance
after subtracting gravity on fixed nodes. Use only the DAT produced by that input.
The recorded baseline used the original STEP. Rebuilding the same dimensions
analytically gives a different baseline mesh. The three 2 mm inputs reproduced
the recorded decks byte for byte in the test environment.
