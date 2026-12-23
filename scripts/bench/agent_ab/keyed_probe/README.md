# Which way does the probe fit?

The [reversed probe](reversed.step) and the [seated probe](seated.step) have the same bounding box. Their shoulders sit at the same height. A key on one side of the shank makes the difference.

| Export | Key direction | Intersection with plate |
| --- | --- | ---: |
| [Initial](initial.step) | +Y, outside the plate | 0 mm³ |
| [Reversed](reversed.step) | −X | 273.6 mm³ |
| [Seated](seated.step) | +X | 0 mm³ |

## What the operator did

A fresh agent received a Chinese description of the parts, starting pose and required checks. It created both solids once. It then used three calls to `cad.replace_part` on the existing probe. The plate stayed fixed.

1. Rotate 120 degrees about world direction [1, −1, 1] through the shoulder centre [95, 32, 55] mm.
2. Translate by [−85, −38, −43] mm. With the shank centred, the key extends 3.8 mm into the wrong wall. The overlap is 3.8 × 6 × 12 = 273.6 mm³.
3. Rotate 180 degrees about world Z through [10, −6, 12] mm to engage the slot.

## Independent check

Reimporting each STEP and intersecting both solids with independently constructed reference shapes confirmed the poses. The shoulder touches the plate, so the minimum whole-part distance is zero. At fixed orientation the seated shank can move 0.20 mm along either in-plane axis in either direction. A 0.21 mm shift caused interference in all four tests.

These are nominal static placements. No insertion path, persistent mate or manufacturing tolerance was evaluated.