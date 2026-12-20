# Uniform boom under illustrative tolerances

**11.9 mm saves 4.8%** against the 12.5 mm baseline (160.948 g nominal).
The earlier 11 mm design passes nominally but exceeds 0.16 mm under the
adverse load and tolerances. The selected design retains about 0.013 mm
displacement reserve in the most demanding samples; stress stays below 90 MPa.

| Thickness (mm) | Nominal / max mass (g) | Nominal U (mm) | Adverse U (mm) | Adverse VM (MPa) |
|---|---:|---:|---:|---:|
| 11.0 | 141.634 / 145.786 | 0.156512 | 0.186232 | 7.555 |
| 11.9 | 153.222 / 157.607 | 0.123763 | 0.146961 | 6.574 |

Service values above use the refined mesh.

Run `conda run -n aieng311 python -B design.py` here with the [parent setup](../README.md).
This regenerates [uniform.step](uniform.step) and [result.json](result.json).
The script reimports both nominal designs and checks the named solids, fixed head,
seating, placement, clearance and overlap against the [brief](../brief.md).

## Bounds and selection

Allow simultaneous variation: thickness ±0.10 mm, bore Ø6.30 ±0.02 mm,
centre within a 0.03 mm radius of (148, 0), E ±5%, density ±2% and
downward force ±10%. All other geometry stays ideal, including the fixed
Ø6 boss. The straight bore stays entirely under the housing (3.16 + 0.03 < 12 mm).
Even at minimum diameter and maximum offset the radial gap is
3.14 − 3 − 0.03 = **0.11 mm**. The flat seat therefore remains clear of
interference. Maximum mass in grams is (4800 − π·3.14²)(t + 0.10)·0.002754.

Screen nominal thicknesses from 6.1 to 12.4 mm in 0.1 mm steps by increasing
mass. Require maximum mass ≤165 g and target 5% displacement reserve in
a cantilever estimate: U = F a²(3L − a)/(6 E I), with L = 160, a = 148,
I = 30(t − 0.10)³/12, F = 33 N and E = 65,550 MPa. This approximates the
pressure by a point load and neglects shear and the hole. At 11.8 mm it
predicts 0.15239 mm, just above the 0.152 target; at 11.9 mm, 0.14855 mm.
This screens candidates, not a proof of minimum mass or a displacement bound.

## Service sampling

Use the original clamped linear solid model and normalize −Z pressure on
the actual meshed seat excluding the bore. For fixed geometry and Poisson
ratio, displacement scales with F/E and stress with F; density affects
only mass because gravity is excluded. Combine maximum load and minimum
E with minimum thickness (expected worst bending). Shift the largest bore
toward the clamp to move the pressure centroid outward. For the new design
also test the small bore at that offset, and the large bore shifted toward
the tip or laterally (±Y are mirror images). Refine the highest-displacement
sample per design from 5 to 3.5 mm target C3D10. The JSON gives reactions,
nodal maxima and peak integration points with element vertices. Sparse
geometry samples cannot certify all combinations, and local clamp stresses
can change with refinement.

## Independent spot check

A reviewer also solved a diagonal offset at a 2.8 mm mesh size: actual
thickness 11.8 mm, bore diameter 6.32 mm and centre (147.976, 0.018) mm.
The nominal 30 N, 69 GPa solve gave 0.126962 mm and 6.265 MPa. Linear
scaling to 33 N and 65.55 GPa gives **0.147008 mm** and **6.892 MPa**.
The change with mesh refinement exceeds the spread between offset
directions on the coarse mesh. The tests support the design choice but
do not identify a unique worst direction.
