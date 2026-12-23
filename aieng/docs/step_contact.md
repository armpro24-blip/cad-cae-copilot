# Planar STEP contact for CalculiX

## One call from the workbench agent

Call `cae.analyze_step` with the absolute STEP path and a `contact` setup.
For two blocks with a 0.04 mm gap, this request clamps the base and drives
the top down 0.06 mm:

```json
{
  "step_path": "/absolute/path/pair.step",
  "mesh_size_mm": 1,
  "contact": {
    "type": "frictionless",
    "max_gap_mm": 0.1,
    "penalty_n_mm3": 200000,
    "materials": [{"young_mpa": 1000, "nu": 0}, {"young_mpa": 2000, "nu": 0}],
    "motions": [
      {"part": 1, "normal": [0, 0, -1], "point_mm": [2, 2, 0], "u_mm": [0, 0, 0]},
      {"part": 2, "normal": [0, 0, 1], "point_mm": [2, 2, 4.04], "u_mm": [0, 0, -0.06]}
    ]
  }
}
```

List materials in STEP solid order. Part numbers start at 1.
Use `null` for free displacement components. Each solid needs independent
restraints. The contact solve uses the imported source STEP and a separate
C3D4 mesh per solid. It leaves the ordinary static setup unchanged.

Read `contact.pairs` for the detected planes, engagement, pressure and gap.
Check `contact.part_reactions_N` and `contact.residual_N` for load transfer
and equilibrium. The project saves this report at `evidence_path`.
Only opposing planar pairs within the search gap participate. Curved interfaces
are excluded. The tool refuses a solve if it finds no eligible pair.
Force loads are unsupported in contact mode. Each pair reports a state:
`open`, `in_contact` or `bonded`.

### Explicit gap bonds

Add `"bonded_pairs": [[1, 2]]` inside `contact` to tie part 1 to part 2.
Other candidates retain frictionless contact. Each bond requires a unique
planar pair within `max_gap_mm`. Parts can occur in only one bond. The
first face must project entirely onto the second. Leave its nodes free of
prescribed motions. CalculiX equations interpolate all three displacement
components from the second mesh, preserving the initial offset. Use this
idealization for small motions. It supplies no adhesive compliance or
failure law.

### Locked bolt contraction

For a single solid Z through-bolt including its head and nut, add
`"bolt_preload": {"part": 3, "shrink_strain": 0.001}` inside `contact`.
The two inward-facing planar bearings must start seated. Leave clearance
around the shank. Restrain X and Y at both outer ends, leaving Z free.
Keep all supports stationary. The bolt cannot participate in a bond.

This equivalent preload approximation replaces a direct
`*PRE-TENSION SECTION` with imposed shrinkage of the whole fastener,
including its ends. CalculiX applies the positive strain as isotropic contraction
using `*EXPANSION` and a unit temperature drop on the bolt, following
[the CalculiX bolt example](https://github.com/Dhondtguido/CalculiX/blob/master/test/bolt.inp).
Both bearings must engage. Each reports `preloaded_by`. At full contraction,
`bolt_preload.retained_force_N` sums internal axial nodal forces across a
mid-grip cut using the deformed tetrahedra and Cauchy stresses. This single
equilibrium step models a locked fit. It excludes torque, threads, force
control and subsequent service loading.

The tool test `test_z_bolt` uses a 20 mm grip, 2 mm diameter shank and two
independently supported annular sleeves. With 0.001 contraction and a
0.6 mm mesh cap, the computed tension was 2.829 N and the support reactions
were -2.829 and +2.829 N. A rigid-head axial spring model divides the
0.020 mm shortening by the sum of the shank and sleeve compliances
`L/(EA)`, predicting 3.017 N. The difference was 6.2% on this mesh.

For compatibility, calls with `load` or `load_cases` and no `contact` still
use the ordinary static pipeline. Touching solids can share mesh nodes,
which forces equal displacement across the interface. Use the explicit
contact mode when surfaces must slide or separate.

## Generate a CalculiX include

Run in a fresh Python process with aieng and the backend CAD extras (CadQuery and Gmsh).

```python
from pathlib import Path
from aieng.assembly.step_contact import step_contact

report, include = step_contact(Path("assembly.step"), max_gap_mm=0.2,
                               mesh_mm=1, penalty_n_mm3=200000)
if include:
    Path("contact.inp").write_text(include, encoding="ascii")
```

Set the gap limit from plausible relative travel. The example uses mm and N.
The report lists one-based solid and face indices in imported traversal order,
centroids, outward normals, separation and projected overlap of trimmed faces.
Only opposing planes within the gap limit qualify (distance tolerance 1e-6 mm).
Curved interfaces are skipped. Empty output means no supported candidate.
Interference, obstruction, competing matches on one face, ambiguous mesh mapping
and non-mm input raise errors. Independent pairs can coexist.

Include the generated file before the analysis step. It defines separate C3D4
meshes, PART1, PART2, etc. element sets and frictionless surface pairs using
the whole selected faces. Supply materials, solid sections, restraints for
each free body, loads and a nonlinear static step. See
`tests/test_step_contact.py` for a displacement-driven solve.
Check mesh and penalty sensitivity and verify engagement from solver results.
The generator predicts possible interfaces, without inferring load paths or
updating the assembly proxy or sizing models.

## Solve a prescribed motion

Install CalculiX on PATH or set `AIENG_CCX_CMD` (for example,
`conda run -n calculix-env ccx`). For two blocks spanning z = 0 to 2 mm
and 2.04 to 4.04 mm, clamp the bottom and drive the top down 0.06 mm:

```python
from pathlib import Path
from aieng.assembly.step_contact_solve import FaceMotion, planar_faces, solve_step_contact

path = Path("pair.step")
print(planar_faces(path))  # check part order and outward normals
result = solve_step_contact(
    path, max_gap_mm=.1, mesh_mm=1, penalty_n_mm3=200000,
    materials={1: (1000, 0), 2: (2000, 0)},  # Young's modulus (MPa), Poisson ratio
    motions=[FaceMotion(1, (0, 0, -1), (0, 0, 0), (0, 0, 0)),
             FaceMotion(2, (0, 0, 1), (0, 0, 4.04), (0, 0, -.06))])
print(result["part_reactions_N"], result["pairs"])
```

Select a unique plane by part, outward unit normal and any point on the
plane. Motion components use global XYZ in mm. Use None for free components.
Restrain all six rigid modes of each solid independently except bolt axial translation. Shared constrained
components count toward the first listed boundary.

The nonlinear static ramp must reach time 1 within 60 seconds. The solver
checks prescribed displacements and resultant reaction balance to 0.1% of
the largest part resultant or 1e-5 N, whichever is larger. The moment check
uses that tolerance times the deformed bounding box diagonal.

Engagement requires peak contact pressure above 1e-6 MPa. The report checks
pressure against the penalty law and gives the minimum signed gap at reported
contact samples (None without samples). Negative values indicate penetration.
The mean plane gap projects whole-face mean nodal motion onto the original
normal. Partial overlap or bending can make it differ from local clearance.

## Blind check: two guided inserts

The supplied STEP had a 0.045 mm gap and 528 mm^2 of overlap.
The engineering brief specified the materials, 0.075 mm gap search,
sliding guides, bed restraint and three absolute ram strokes.
The workflow selected opposing planes and solved each stroke from the
original geometry. CalculiX 2.23 reached full load in ten increments each.

| Stroke (mm) | Bed Z (N) | Ram Z (N) | Analytical bed Z (N) | Mean plane gap (mm) |
| ---: | ---: | ---: | ---: | ---: |
| 0.020 | 0 | 6.1e-12 | 0 | 0.025 |
| 0.051 | 34497.9935 | -34497.9926 | 34560 | -6.53e-6 |
| 0.056 | 63209.1349 | -63209.1352 | 63360 | -1.20e-5 |

Independent scoring confirmed the open and two load-bearing states,
signed reactions, equilibrium, gaps and displacement means. The largest
engaged bed reaction error was 0.239% after rounding. The API reports
nodal face means. A separate recorder integrated displacement over
tetrahedron volumes and horizontal face areas for the blind comparison.
Those means passed the 3% elastic tolerance.

The run used one 1,805-element C3D4 mesh with a 3 mm size cap and a
penalty of 1e7 N/mm^3. Mesh convergence remains untested. NLGEOM includes
geometric nonlinearity and approximates the requested small-displacement
model at these strokes.
