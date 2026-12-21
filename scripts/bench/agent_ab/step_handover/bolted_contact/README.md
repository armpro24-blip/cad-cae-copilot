# Does the bolt take load?

## Six decisions and the contact check

At 200 N the screen kept the simple model for all three gaps. At 600 N
the gap determined which model to use:

| Gap per side | Decision at 600 N | Fine contact reference: neck force | End displacement |
|---|---|---:|---:|
| [0.08 mm](bearing_80um.step) | Expect bearing; solve contact | 150.32 N | 0.28568 mm |
| [0.13 mm](bearing_130um.step) | Uncertain; solve contact | 0 N | 0.31753 mm |
| [0.25 mm](bearing_250um.step) | Assume open | 0 N | 0.31833 mm |

Ignoring bearing in the tight fit would overpredict end displacement by
about 11%. All four cases selected for simplification had zero neck
reaction in the fine reference and at most 0.54% displacement error.
The intermediate gap illustrates why the screen can escalate even when
the detailed result is open. The furthest wall motion can occur outside
the bolt footprint.

The selective run executed three linear jobs and two contact jobs
(25.34 summed job seconds). The [separate audit](results.json) recorded
25.25 summed seconds for that subset versus 47.60 for all six fine
references. The entire audit cost 65.34 summed seconds including the
extra checks. These are job costs on one host, not wall-clock speedups.

A reviewer independently reimported all three assemblies. In separate
600 N tight-fit probes, halving transverse spacing gave 147.92 N at the
neck and reducing the penalty tenfold gave 147.24 N. At the intermediate
gap the finer transverse grid still gave zero force, with about 0.002 mm
remaining at the closest sampled wall node within the footprint. Small
changes could matter there. This benchmark does not locate exact contact
onset or establish joint strength.

## Reproduce the decision and audit

Run `conda run -n aieng311 python benchmark.py` here with conda on PATH
(tested CadQuery 2.7.0, NumPy 2.4.4, CalculiX 2.23 via calculix-env).
Default: JSON to stdout only, with decks in TEMP. Three linear solves feed
all six screens. Only escalations get 1 mm contact solves. In each
`selected` result, `linear_assume_open` scales end displacement and assumes
zero transfer; `contact_nominal` reports solved displacement and reaction,
even for an inconclusive screen. Tolerance-wide behavior remains unresolved.
Contact solver failures yield `unresolved` with null values and nonzero exit;
screen failure aborts. `completed_cost` sums successful jobs only.

Append `--audit` to regenerate (overwrite) the three named STEP assemblies
and results.json beside the script, including both contact grids for all cases.
STEP and structured C3D8 decks share dimensions; the solver does not mesh STEP.
Reimport checks two volumes and no solid overlap.

An 80 × 24 × 4 mm elastic strip (2000 MPa, ν=0.35), fixed at x=0, sees
uniform axial pull at x=80. A grounded square-neck bolt sits in a 12 mm
wide slot centered at x=50. Filename gap is **per side along x** in µm.
The detailed model uses only the fixed 10 mm square neck across the strip
thickness. Its left face can bear against the upstream slot wall (NLGEOM,
frictionless surface contact, linear penalty 200000 N/mm³). No preload,
thread, head contact, bolt flexure or other interfaces. This tests global
displacement and load sharing, not strength or real joint safety.

Before any reference solves, scale one linear 2 mm no-bolt solve per gap.
Compare peak wall advance × (1 ± 5% load) × (1 ± 25% model allowance)
against gap ± 0.01 mm. These are assumed guards, not certified bounds.
Only strict separation below the gap permits simplification. Above it,
expect bearing; overlap or equality is inconclusive. Both trigger fine
contact at nominal inputs; no claim across tolerance extremes. The wall
maximum includes corners outside the bolt footprint, so exceeding the gap
does not prove contact. Use resisting x reaction on the fixed neck.

Audit every case, including skipped solves. Require x imbalance <0.1% of
load and changes below 5% of fine mean end-node displacement and 5 percentage
points of bolt load share between nominal 2×1×2 and 1 mm grids. Both align
with neck edges: an initial 2 mm transverse grid missed them and shifted
the tight-fit share by 6.65 points. This is sensitivity, not convergence.
Simplified cases must stay open with <0.1% bolt share and <5% displacement
error; expected bearing must exceed 0.1%. Failed checks invalidate the run.

Costs reuse fine jobs: adaptive = screens plus escalations, all_fine =
six references, audit_extra = additional jobs beyond adaptive. Seconds sum
per-job elapsed times including launcher overhead, not parallel wall time.

## Screen a gap in your own solved project

For two opposing planar faces, the Python API reads both displacement fields from a trusted, current `.aieng` project. Run a single linear static CalculiX case with proportional loading, free of contact, using `cae.run_solver` with metrics extraction. The preliminary model must be stable without contact. Use millimetres and global XYZ coordinates.

Here is a separate check with two bars moving toward one another. Supply the actual run and load case IDs, all mesh node IDs on each face, and a normal pointing from A to B. The two example planes lie at z = 10 and 10.15 mm.

```python
from aieng.assembly.clearance import screen_loaded_clearance

result = screen_loaded_clearance(
    package, run_id="run_001", load_case_id="load_case_001",
    surface_a=lower_face_ids, surface_b=upper_face_ids, normal=(0, 0, 1),
    gap_mm=0.15, gap_tolerance_mm=0.01, load_fraction=0.05, model_fraction=0.25,
)
screen = result["loaded_clearance"]
print(result["free_closing_mm"], screen["status"], screen["route"])
```

The two ends moved 0.08 and 0.12 mm, giving 0.20 mm of relative approach. The assumed load and model allowances give 0.1425 to 0.2625 mm. This overlaps the 0.14 to 0.16 mm gap range, so the screen recommends nonlinear contact analysis.

Use `parameters={"loaded_clearance": screen["evidence"]}` on the corresponding clearance mate. Recompute after changes. The caller must verify the face selection and model allowances. The two extreme projected motions can occur at different locations. Treat a closure prediction as a reason to run contact analysis, never as a contact force.
