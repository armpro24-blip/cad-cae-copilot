# Planar STEP contact for CalculiX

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
Restrain all six rigid modes of each solid independently. Shared constrained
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
