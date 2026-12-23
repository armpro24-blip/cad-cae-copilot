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
