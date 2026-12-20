# Should a stress peak trigger reinforcement?

The sharp and rounded notches call for different checks. Neither peak justified
an automatic design change in this trial.

We pulled a 48 by 22 mm plate with a 7 mm deep edge cut at a nominal axial
stress of 10 MPa. One end was fixed and the other carried a distributed force.
Each row shows three CalculiX solves on successively finer C3D10 meshes.

| Stock | Notch | Peak von Mises stress, coarse to fine (MPa) | What to check next |
|---|---|---|---|
| 1.2 mm | Sharp | 59.52, 75.63, 79.29 | Resolve the thickness. The fine-grid convergence index (GCI) of 1.16% alone is misleading. |
| 1.2 mm | Rounded | 52.24, 52.51, 52.24 | Resolve the thickness. The peak oscillates. |
| 6 mm | Sharp | 55.55, 50.16, 65.11 | Check the modeled radius. The maximum moves along the edge by up to 2.25 mm. |
| 6 mm | Rounded | 49.03, 52.02, 53.64 | Refine near the stable peak. Its GCI of 8.33% exceeds the 5% threshold. |

The [thin](result.json) and [thick](thick.json) records preserve the original
solver observations and messages. Replaying them with the updated guidance
kept all four diagnoses inconclusive. The trials demonstrate when to withhold
advice. Only synthetic tests exercised both positive classifications.

## Does the stress around the peak change too?

The [local probe](local_probe.py) centered a refinement box on the median
peak coordinates in each 6 mm plate. It reduced the local target size from
1.00 to 0.65 mm while keeping the outer target at 2.45 mm. The maximum
moved on both plates, so we also sampled the same three midplane points
1, 2 and 3 mm inward from each notch root.

| Notch | Peak (MPa) | Peak change | Change at 1 mm | At 2 mm | At 3 mm |
|---|---|---|---|---|---|
| Sharp | 74.38 to 93.01 | +25.04% | -3.56% | +0.72% | +0.78% |
| Rounded | 52.92 to 52.74 | -0.33% | +0.20% | +0.03% | -0.41% |

The sharp peak was much more sensitive to mesh size than the surrounding
stress. Check the physical corner radius before sizing reinforcement.
The rounded peak and nearby stresses changed by less than 0.5%.
Two local grids and one sampling line cannot establish a singularity or
global convergence. Both holds remain in place.

To reproduce the [four local solves](local.json), use the environment below
and run the probe with `--mesh` first, then `--solve` in an empty directory.
The probe reads the archived thick-plate results directly.

## When does the standard study refine locally?

By default, `cae.mesh_convergence` reserves no extra budget beyond six solves.
For an unresolved peak it checks the last three global grids. It needs reliable
quadratic tetrahedra, a consistent peak region, supported loads and enough
budget for two local solves. Each local mesh is capped at 30,000 tetrahedra.
Set `auto_local: false` to run only the requested global grids.

The tool refines a sphere around the finest global peak and checks that the
local corner density increased. It compares the maximum with three fixed
interior points along an inward line. A moving maximum can follow one
unambiguous straight concave CAD edge inside the sphere. The line stays fixed.

| 6 mm plate | Local peak (MPa) | Peak change | Largest absolute change on the line | Local assessment |
|---|---|---|---|---|
| Sharp | 74.87 to 97.75 | +30.56% | 4.24% | Suspected singularity |
| Rounded | 52.72 to 52.81 | +0.17% | 0.35% | Stable hotspot candidate |

These screening rules require all three nearby changes to stay within 5%.
An edge peak must grow by at least 15% and exceed the finest global peak.
An unflagged peak must stay within 5% of both the first local and finest
global peaks. Other patterns remain unresolved. These are heuristic thresholds.

The [recorded studies](automatic.json) used three global and two local solves
each. The sharp study initially stopped when the peak moved 3.25 mm. We
reran it after adding edge identification and kept the earlier rounded
study, which used point matching. Both global diagnoses remain inconclusive.
Read `local_probe` for the local assessment. Only the global grids enter the GCI.

Run `python /path/to/run.py --solve --automatic` in the environment below
to repeat the automatic studies. The older modes disable local follow-up.

## How to read the report

Run `cae.mesh_convergence` with `max_von_mises_stress`. The tool tracks the
global peak across three reliable meshes with the same element order.
A growing, divergent peak at a consistent concave corner suggests a singularity.
A stable peak away from flagged features can qualify as a resolved hotspot
when it converges monotonically in the asymptotic range. Reinforcement still
requires a failed safety target and evidence at the specific feature.

An inconclusive or suspect diagnosis pauses automatic reinforcement and
thinning. The measured stress and failed constraints remain visible.
A displacement study cannot clear the hold.

## Which regions need more material?

For a strength screen, map a face set to its unique feature in the feature graph
with `maps_to.role: analysis_region` and the matching `feature_id`. Supply the
active material's `allowable_stress_mpa`, or its yield strength in MPa and a
minimum safety factor. The strictest applicable limit governs.

The standard study reuses the stress fields. It compares each mapped surface
peak with the allowable using the regional GCI estimate. A lower estimate
above the limit flags reinforcement. A reduction candidate needs an upper
estimate at or below the allowable divided by 1.2, global stress clearance
and converged displacement within any specified limit. This margin is a
screening rule. Re-solve the modified design before accepting it.

In the [rounded notch trial](strength.json), a hypothetical yield strength
of 75 MPa and a safety factor of 1.5 gave a 50 MPa allowable. The measured
peaks were 52.02, 53.64 and 52.47 MPa. Displacement converged, but the
stress oscillated. The tool held both edits and left the exceedance unresolved.
The reinforcement and reduction paths have been tested with synthetic
converged fields. Run `python /path/to/strength.py` in the environment below
for the three global solves. The trial disables the separate local probe.

## Reproduce

From an empty temporary directory, use the backend Python environment with
CadQuery, Gmsh and CalculiX configured. Set `AIENG_CCX_CMD` if needed.
Run `python /path/to/run.py --mesh --thick` to check mesh spacing and thickness
without solving. Replace `--mesh` with `--solve` for six solves and a new
`thick.json`. Omit `--thick` for the thin comparison.
