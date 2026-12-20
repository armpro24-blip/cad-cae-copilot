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

## Reproduce

From an empty temporary directory, use the backend Python environment with
CadQuery, Gmsh and CalculiX configured. Set `AIENG_CCX_CMD` if needed.
Run `python /path/to/run.py --mesh --thick` to check mesh spacing and thickness
without solving. Replace `--mesh` with `--solve` for six solves and a new
`thick.json`. Omit `--thick` for the thin comparison.
