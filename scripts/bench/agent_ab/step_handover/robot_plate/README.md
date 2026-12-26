# A four-cup vacuum gripper

**Keep the crossed arms for the next design review.** They remove 299 g while keeping predicted peak displacement below 0.10 mm on both meshes. The calculation assumes a rigid hub. A flexible mount could change that decision.

[Drilled blank](before.step) · [Crossed arms](after.step) · [Geometry checks](geometry.json) · [Coarse mesh](coarse.json) · [Fine mesh](fine.json)

![The fixed centre bore and four simultaneous loads on the finer displacement field](../../../../../docs/assets/gripper/loads.png)

## Open the solved project

[Download carrier.aieng](https://github.com/armpro24-blip/cad-cae-copilot/raw/refs/heads/main/docs/assets/gripper/carrier.aieng) and [start the workbench](../../../../../README.md#develop-from-source). In the top bar, click the project name or **No project open**, select **Import as new project** and choose the downloaded file. The viewer reads the saved results without a solver or an AI session.

Check the fixed hub and the four downward loads. The colours show displacement magnitude in mm on the finer mesh, not stress. Expand **Review details and limitations** for the design decision, mesh comparison and machining checks.

To audit the evidence outside the viewer, open a copy of the package as a ZIP archive:

| Question | Where to look |
| :--- | :--- |
| What changed? | Compare `geometry/blank.step` with `geometry/source.step`. The five protected rings are in `ai/protected_regions.json`. |
| What was fixed and loaded? | `simulation/setup.json` lists the bore walls. Each run's `solver_input.inp` gives the nodal loads and hub restraint. |
| Which result am I seeing? | `results/design_review.json` links to the finer `run_002`. Under `simulation/runs/`, both `run_001` and `run_002` contain the raw `outputs/result.frd`, reactions and peak locations. |

If the viewer reports an incomplete review, check the missing or changed evidence before relying on the saved decision.

## The brief

Give the agent the interfaces and the load, leaving the shape open:

> Start with a 180 × 124 × 12 mm aluminium plate. Remove at least 40% of the drilled mass. Keep the centre bore and four cup bores in place, with full-depth mounting rings. Leave at least 3 mm of material in each web. Use a 6 mm end mill on a three-axis machine. Keep peak displacement below 0.10 mm. Screen the geometry before spending a solve and check the result on a finer mesh.

The origin lies at the centre of the bottom face. All forces act together along negative Z, distributed over the cylindrical walls.

| Bore centres (mm) | Bore radius | Keep material out to | Condition |
| :--- | ---: | ---: | :--- |
| (0, 0) | 12 mm | 22 mm | Fix all translations |
| (+70, ±42) | 5 mm | 11 mm | 200 N per bore |
| (−70, ±42) | 5 mm | 11 mm | 100 N per bore |

## Where the material went

The agent joined opposite cup centres with two 38 mm wide arms. The arms carry the loads straight to the hub. Cutting the outer profile removes material between them and leaves both faces flat. Each arm ends in a 19 mm radius. The inside corners have 6 mm fillets.

Reimporting the STEP files confirmed one closed solid inside the blank and all five rings intact. At 2,700 kg/m³, the computed mass fell from **698.332 to 399.282 g**. The project cutter check found a vertical approach from above or below at all 3,044 samples. A machinist still needs to check fixturing, tool length, holder clearance and the through-cut sequence.

## When to stop solving

A trial mesh at 4.8 mm contained an inverted element. The agent discarded it before solving. Both meshes below had positive minimum Jacobian determinants. CalculiX used quadratic tetrahedra, linear elasticity (69 GPa, Poisson ratio 0.33) and a static load.

| Gmsh size cap | Elements | Hub reaction along Z | Peak displacement magnitude |
| ---: | ---: | ---: | ---: |
| 4.5 mm | 15,640 | +600 N | 0.084089 mm |
| 3.2 mm | 29,675 | +600 N | 0.084302 mm |

The reactions balance the applied 600 N. The finer mesh puts the peak at the outer edge on the more heavily loaded side. Its peak differs by **0.000213 mm** from the first result, compared with **0.015698 mm** left to the limit. That was enough to retain the shape for this stiffness study. At a tighter limit of 0.0842 mm, the coarse mesh passes and the finer mesh fails. Check convergence before accepting that limit. The difference between meshes is not an error bound. Strength, fatigue and actual mount compliance remain open.

## Repack the published evidence

From this case directory, with the repository's `aieng` package installed, run
`python package.py EXTRACTED_DIR OUTPUT.aieng` on an unpacked copy of the
published archive. Use a new output path. The builder checks the original study
inputs and results. A fresh simulation is a separate study.

## Reproduce the study

This is a scripted reconstruction of an autonomous design trial, not a recording of viewer clicks. The agent used CadQuery for CAD, the project's CNC screen and FRD reader, Gmsh for meshing and CalculiX for solving. The colour map shows displacement magnitude on the undeformed mesh.

From this directory, use Python with the repository's `aieng` package, CadQuery, NumPy, Gmsh and the backend CNC dependencies installed. Set `CCX` to the absolute path of the CalculiX executable. Choose a fresh temporary directory for `OUT`. Keep Python assertions enabled.

```bash
set -eu
mkdir -p "${OUT:?Set OUT to a fresh temporary directory}"
python carrier.py "$OUT/design"
python solve.py "$OUT/design" "$CCX" 4.5
python solve.py "$OUT/design" "$CCX" 3.2
```

Compare the generated `geometry.json` and each run's `result.json` with the linked records. Check the hub reaction in each `plate.dat`. Export timestamps can change STEP hashes between runs. Mesh counts can vary with Gmsh versions.

To rebuild the figure, install the dependencies in [render.py](render.py) and Pillow. Set `REGULAR` and `BOLD` to matching TrueType font files (the published figure uses Segoe UI).

```bash
python render.py "$OUT"
python render.py "$OUT" --loads "$OUT/design/h3.2/result.json" "$OUT/loads.png" "$BOLD"
python animate.py "$OUT" "$OUT/design/geometry.json" "$OUT/design/h3.2/result.json" "$OUT/carrier.gif" "$REGULAR" "$BOLD"
```
