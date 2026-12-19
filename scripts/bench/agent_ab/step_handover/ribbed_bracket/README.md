# Blind ribbed bracket: eccentric loading

The designer selected the [first candidate](final.step) unchanged. It saved 18.17% of the mass and the calculated peak displacement increased by 10.12%. The screen found no obstruction, so this trial did not exercise correction after rejection.

The design worker received the geometry, material, constraints and the unchanged CNC module. It had no access to the stock solve or previous designs. Another worker prepared the stock and a common evaluation script. The coordinator evaluated the frozen submission without sending design feedback. The designer used the screen directly, outside the sizing sweep.

## Fixed brief

Starting from the [machined blank](stock.step), aim for at least 10% mass reduction with peak displacement at most 125% of stock. Keep one solid, no sealed voids, nominal walls and ligaments of at least 3 mm, the entire raised pad and four annuli of radii 6 to 9 mm around the bores. Use a straight 10 mm flat end mill with any of the six signed Cartesian spindle directions and manual reorientation.

Fully fix the four cylindrical bore walls. Apply 300 N along Y and 1,000 N downward together, distributed uniformly on the 240 square mm top pad on one rib. Linear static aluminium: 69,000 MPa Young's modulus, Poisson ratio 0.33, density 2,700 kg/m³. The restraints idealize the mounting bolts.

## Evidence

| Model | Mass (g) | Peak displacement (mm) | C3D10 elements | Minimum scaled Jacobian |
|---|---:|---:|---:|---:|
| [Stock](stock.json) | 456.94 | 0.054793 | 43,696 | 0.7413 |
| [First and final](result.json) | 373.91 | 0.060335 | 40,115 | 0.0043 |

The agent shortened both rib tails by 12 mm and removed the free outer base wings starting at x = 66 mm with 7 mm blends. Its [pre-solve estimate](trace.json) predicted a 22% increase using a simplified tip model. Both full-model peaks occurred at (120, 32, 44) mm. Reactions balanced the applied load. The [common judge](judge.py) verified the four restraints, pad, stock containment and protected volumes.

Gmsh 4.15.2 and CalculiX 2.23 were run once per shape with a 3 mm target. Rechecking the actual decks found two candidate elements with scaled Jacobian below 0.1 near the tangent rib transitions. Both had positive determinants. The result is preliminary. Verify local mesh quality and displacement sensitivity before relying on the margin. Strength remains untested.

The unchanged access screen cleared all 1,340 samples. Independently subtracting the nominal +Z cutter envelopes described in the trace from stock left zero Boolean difference volume in either direction against the candidate. This assumes sufficient reach and clearance. No holder, fixture, tolerance or physical machining validation was performed.

## Replay

The first STEP and STL were identical to the final pair. Their hashes appear in trace.json. Pass final.stl bytes to app.cnc_access.screen_cnc_access with tool_diameter_mm and directions from screen.evidence. Run builder.py with CadQuery 2.7 only in an empty scratch directory because it writes fixed output names. Use build_reference.py in a separate empty directory for the blank and protected solids.

For a new solve, copy judge.py, build_reference.py, stock.step, protected.step, stock.json and final.step to a fresh directory. Run python judge.py prepare final.step check.json in the CAD environment. Inside check.work run CalculiX 2.23 with ccx job and capture stdout as ccx.log. From the parent run python judge.py finish final.step check.json --baseline stock.json. The reference run uses stock.step and a fresh output name without the baseline argument.

## Local mesh sensitivity: does repairing the two curved elements change displacement?

A separate worker received the STEP, original input deck and meshing scripts without the locations or number of defects. It identified two near-singular C3D10s at the tangent joins of the R7 blends and ribs. The original Copilot check evaluated only the four corners and reported ok. It missed the distortion at the curved midsides.

The [case-specific experiment](repair.py) moved two midside nodes along the CAD arcs from 50% to 58% of their edge spans measured from the tangent tips. Only those coordinate lines changed. This preserves the STEP and connectivity but changes how quadratic faces approximate the arcs. This script replays a known mesh and is not an automatic production repair.

| Quantity | Original | Adjusted |
|---|---:|---:|
| C3D10 elements | 40,115 | 40,115 |
| Minimum scaled Jacobian | 0.00430 | 0.35071 |
| Minimum signed inverse condition number | 0.00113 | 0.07586 |
| Maximum sampled radial error on the two affected faces (mm) | 0.000064 | 0.00777 |
| Reported peak displacement (mm) | 0.0603354 | 0.0603354 |

The [mesh diagnostics](quality.json) precede the [single additional solve](improved.json). Both affected elements remain below 0.1 in signed inverse condition number. The peak remained at (120, 32, 44) mm within the precision of the recorded displacements. At 66,397 shared positions the largest displacement vector difference was 6.13e-7 mm. The independent [deck and DAT comparison](audit.py) checked material, bore restraints, distributed forces, stationary supports and reaction balance. This supports the original displacement decision under this local perturbation. It gives no global convergence bound or local stress validation.

To replay with Gmsh 4.15.2, work in a disposable copy. Use the original prepare command above and copy check.work/job.inp to baseline.inp. Run python repair.py. It checks the original mesh before producing improved.work/job.inp. Run CalculiX 2.23 there as above and capture ccx.log. From the parent run python judge.py finish final.step improved.json --baseline stock.json after excluding improved.json and quality.json when making the disposable copy. Compare both solved pairs with python audit.py baseline.inp check.work/job.dat improved.work/job.inp improved.work/job.dat.

## Autonomous local repair

The [opt-in replay](autonomous.py) identified both distorted elements from the mesh and moved two unrestrained midside nodes along CAD curves by 0.04568 mm each. It takes no element IDs, coordinates or repair distances as input. The [repair routine](../../../../../aieng-ui/backend/app/curved_mesh_repair.py) tries bounded shifts in both directions. Each incident tetrahedron must retain or improve all three quality measures. The routine stops trying a node once the patch clears the 0.1 scaled Jacobian threshold.

The [paired results](autonomous.json) show a minimum scaled Jacobian of 0.10677 after repair, up from 0.00430. The minimum signed inverse condition number rose from 0.00113 to 0.02665 and remains low. The largest sampled distance to the underlying CAD surfaces on affected faces increased from 0.000064 to 0.00239 mm. The replay samples quadratic triangles at 1/100 barycentric spacing.

Only two coordinate lines changed. One additional solve gave the same reported peak of 0.0603354 mm at the same location, below the design limit of 0.0684912 mm. The maximum displacement vector difference across 66,397 shared positions was 1.90e-7 mm. This supports the displacement decision under this perturbation. Local stress accuracy and global convergence remain open.

Use the original final.step run above to supply baseline.inp and baseline.dat from check.work/job.inp and check.work/job.dat. Copy just those two renamed files to a fresh directory. From there, run the script **in the repository** with the backend dependencies, Gmsh 4.15.2 and CalculiX 2.23. Replace SCRIPT with the absolute path to autonomous.py:

```text
python SCRIPT prepare
ccx -i job > ccx.log
python SCRIPT verify
```

Review the reported geometry deviation and residual quality before solving. Preparation checks the exported deck and diagnostics. Verification checks the input hashes, both displacement fields, supports, loads, reactions and the original displacement limit. Default meshing remains unchanged.
