# Can a second agent redesign a part from STEP and a brief?

Agent A supplied [the original solid](part.step) and [the engineering brief](brief.md). Agent B received copies of these two files in a separate session, without A's construction script, conversation or design suggestions. A human authorized B's proposed machining operation before execution. The sessions had separate working folders, not an operating-system sandbox.

B rebuilt the bridge and milled a full-width recess into the underside between the supports. The cut is 7.3 mm deep with 5 mm blends. Reimporting [the resulting STEP](bridge.step) gave one valid solid. Boolean differences found no added material and confined the removal to the central 120 mm span below the protected seat.

| Criterion | Required | First design |
| --- | ---: | ---: |
| Mass reduction from 558.48 g | at least 18% | 20.08% (446.34 g) |
| Maximum absolute vertical displacement on the loaded face | at most 0.120 mm | below 0.03328 mm |
| Peak unaveraged von Mises stress outside the support exclusion | at most 100 MPa | 38.49 MPa |

## What was checked

B used the workbench for modeling and one linear static solve (3 mm target size, 56,549 C3D10 elements). The input deck fixed exactly the 2,050 bottom support nodes. The nodal loads matched uniform pressure over 292 quadratic face triangles and summed to 4,000 N downward.

The dashboard's global displacement magnitude and averaged nodal stress do not answer the brief. B used additional postprocessing: nodal samples and quadratic Bernstein bounds placed the loaded-face maximum between 0.03325 and 0.03328 mm. B reconstructed integration-point stresses from the displacement field.

A separate CalculiX solve on the same deck requested S and COORD via EL PRINT. Of 226,196 integration points, 210,551 were at least 5 mm from the fixed patches by shortest 3D distance, accounting for corner rounds and holes. The peak in that set was 38.49 MPa near (19.85, 2.64, 24.00) mm, matching B's estimate.

This checks the handoff and the specified limits on one mesh. It does not establish mesh convergence or qualify the part for service.

## Does refinement confirm the first result?

**Unresolved after four solves.** All four meshes met both limits, but the peak stress did not settle. The study kept the same solid and brief. Its 3 mm mesh has 46,132 elements, so the earlier 56,549-element audit is a separate check, not another refinement level.

| Target size (mm) | C3D10 elements | Loaded-face displacement upper bound (mm, rounded) | Eligible peak (MPa) |
| ---: | ---: | ---: | ---: |
| 6 | 7,489 | 0.032986 | 32.70 |
| 4 | 20,406 | 0.033180 | 37.44 |
| 3 | 46,132 | 0.033277 | 37.09 |
| 2.2 | 107,337 | 0.033297 | 39.23 |

The runner checks the latest three meshes after each refinement. It stops early if both quantities pass. The study requires monotone asymptotic convergence, an observed order above zero and at most four, and a grid convergence index (GCI) of at most 5%. Each value must meet its limit, with room on the finest mesh for the larger of the last change and the GCI allowance. The stress peak must stay within one finest target size after accounting for symmetry. These are study-specific checks, fixed before solving.

The first three meshes passed for displacement but not stress, triggering the fourth solve. The displacement bound then changed by just 0.000020 mm, but the apparent order of 5.87 exceeded the preset ceiling. The stress change grew from 0.36 to 2.14 MPa. Peak locations near the load pad differed by up to 3.94 mm after symmetry mapping, beyond the 2.2 mm tolerance. The next useful check is local refinement at that transition before changing the design.

[Recorded values and decisions](convergence_results.json) · [Runner](convergence.py) · [Tests](test_convergence.py)

From this directory with an editable aieng installation, NumPy, Gmsh 4.15.2 and CalculiX 2.23:

```sh
python -m pytest -q test_convergence.py
python convergence.py /absolute/path/to/ccx
```

The tests replay the decisions without solving. The runner prints JSON and returns 0 for verification or 2 for an unresolved study. Check the trace to distinguish an exhausted budget from invalid evidence.
