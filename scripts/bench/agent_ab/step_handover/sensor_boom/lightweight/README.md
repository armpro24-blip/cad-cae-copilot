# How much lighter can the sensor boom be?

The 11 mm [uniform arm](uniform.step) saves **12%** over the previous design and meets the [original brief](../brief.md). If the designer can mill the underside on a slope, the [tapered arm](tapered.step) saves **25%**. That option needs a change to the uniform-section requirement.

| Arm | Mass (g) | Peak displacement (mm) | Peak stress (MPa) |
|---|---:|---:|---:|
| Previous, 12.5 mm | 160.948 | 0.106866 | 5.413 |
| Uniform, 11 mm | 141.634 | 0.156512 | 6.737 |
| Tapered, 13.9 to 6 mm | 120.768 | 0.158704 | 4.569 |

These results use the 3.5 mm target mesh and the same 30 N load. The taper keeps material near the clamp, where bending is greatest. It ends at x = 136 mm, leaving the last 24 mm flat beneath the optical head. Both designs retain the head position, 0.15 mm radial gap and full seating area, with zero solid overlap.

## Search and verification

[The search](search.py) ranks 81 uniform and 3,240 tapered sections by mass after screening deflection with a bending estimate calibrated to the previous design. The solver rejected the first two tapered candidates: both exceeded 0.16 mm. Ten CalculiX solves covered the baseline and four candidates at 5 and 3.5 mm. See the [run record](result.json) for the rejected options, mesh counts, reactions and peak locations. The estimate can exclude feasible designs, so the search gives candidates rather than a global minimum.

An independent reviewer checked the delivered solids, reproduced the accepted solves and ran the same pipeline at 2.25 mm. Displacements were 0.156607 and 0.158754 mm, respectively, and peak stresses were 7.324 and 5.025 MPa against 90 MPa. The tapered arm leaves 0.001246 mm of displacement margin. These are nominal results. Manufacturing tolerances and clamp flexibility could consume that margin. Peak stress near the fixed corner still rose with refinement.

To replay in a disposable checkout, use the [parent environment](../README.md) and run `conda run -n aieng311 python -B search.py` from this folder. This regenerates both STEP files and the run record. For the extra refinement, set `SIZES = (2.25,)` on the imported search module and call `check(HERE / "uniform.step")` and `check(HERE / "tapered.step", 6.0)` in its namespace.
