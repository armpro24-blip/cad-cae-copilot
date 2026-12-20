# Keeping the stiffness margin with a lighter taper

If the underside can slope, [this boom](tapered.step) saves **16.25 g (10.6%)** compared with the [11.9 mm uniform design](../README.md). It keeps the flat seat and fixed head. The [original brief](../../brief.md) requires uniform thickness, so this alternative needs approval for that geometry change.

| Design | Nominal mass (g) | Upper mass bound (g) | Adverse displacement (mm) |
|---|---:|---:|---:|
| Uniform 11.9 mm | 153.222 | 157.607 | 0.146961 |
| Taper 13.9 to 8.2 mm | 136.977 | 141.035 | 0.144669 |

Both values in the last column use a 3.5 mm target mesh at 33 N and 65.55 GPa with the thinnest allowed endpoints for each design. The displacement limit is 0.16 mm. The earlier [6 mm pad](../../lightweight/README.md) could fall below the physical 6 mm minimum with machining variation. Even at exactly 6 mm, with a 13.8 mm root, that design reached 0.186519 mm.

## What changed

The new underside slopes from the clamp to x = 136 mm. The final 24 mm stay flat. Apply the [same illustrative bounds](../README.md) with independent ±0.10 mm thickness deviations at the two endpoints. The thickness then stays between 8.1 and 14 mm. The heaviest combination has both endpoints thick, the smallest bore and the highest density. The minimum radial clearance remains 0.11 mm.

[The script](design.py) screened 3,081 pairs on a 0.1 mm grid. A point-load estimate with a 0.0015 mm buffer below the 0.147 mm study target and the mass check retained 412. The lightest survivor passed. This is a screened choice, not a global optimum.

## Verification

The [13 solves](result.json) cover nominal checks, the earlier taper, all four endpoint corners and refinements. Bore size and offset vary at the thin corner. The adverse mesh starts as a uniform bar and stretches vertically upstream of the pad. Mesh sizes refer to the initial mesh. At 2.8 mm the thin corner with a 6.32 mm bore at (147.97, 0) gave 0.144694 mm.

An independent reviewer meshed the same adverse geometry directly in Gmsh (14,648 C3D10 elements) and reused the CalculiX pipeline. The support balanced 33 N. Peak displacement was 0.144722 mm and peak von Mises stress was 5.32 MPa against 90 MPa. These checks cover sampled geometries. They do not certify every tolerance combination or establish convergence of local clamp stress.

To regenerate the STEP and run record in a disposable checkout, use the [parent setup](../../README.md) and run `conda run -n aieng311 python -B design.py` from this folder.
