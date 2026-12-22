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

[Recorded values and decisions](convergence_results.json) Â· [Runner](convergence.py) Â· [Tests](test_convergence.py)

From this directory with an editable aieng installation, NumPy, Gmsh 4.15.2 and CalculiX 2.23:

```sh
python -m pytest -q test_convergence.py
python convergence.py /absolute/path/to/ccx
```

The tests replay the decisions without solving. The runner prints JSON and returns 0 for verification or 2 for an unresolved study. Check the trace to distinguish an exhausted budget from invalid evidence.

## Can targeted refinement settle the stress peak for less work?

**Less work by element count, but stress stability remains unresolved.** The [targeted runner](targeted.py) uses the 6 and 4 mm stress peaks and their symmetric counterparts to select 5 mm radius cores. It keeps a 4 mm background target and grades the mesh over an 8 mm transition. Before solving, it checks mesh quality, actual core resolution and far-field changes. A mesh-only screen rejected a 2 mm target for insufficient refinement and 0.65 mm for poor element quality.

| Core target (mm) | Loaded-face upper bound (mm, rounded) | Eligible peak (MPa) | Solve and I/O (s) |
| ---: | ---: | ---: | ---: |
| 1.65 | 0.033220 | 37.11 | 9.08 |
| 1.15 | 0.033230 | 38.36 | 14.89 |
| 0.85 | 0.033227 | 39.29 | 26.89 |

All three peaks fell inside the selected cores. The displacement range relative to the final value was 0.0294% (limit 1%). Stress varied by 5.55% (limit 5%), and peak drift after symmetry mapping reached 1.50 mm (limit 0.85 mm). This tests local sensitivity, not global mesh convergence. Outside 17 mm of the selected centers, the final element count changed by +4.9% and the median longest edge by -1.7% relative to the background mesh. Connectivity was not frozen.

Including the two seed solves, the targeted path accumulated 123,491 elements and 568,659 free degrees of freedom versus 181,364 and 815,475 for the global path. These totals compare alternative paths, not elapsed speed. The three additional solves used 95,596 elements in total. The runner took 53.42 seconds excluding seed solves and exploratory screening. No comparable global timing was recorded.

[Results and stop decisions](targeted_results.json) Â· [Tests](test_targeted.py)

Use the same environment as above. Run `python -m pytest -q test_convergence.py test_targeted.py` to replay the checks or `python targeted.py /absolute/path/to/ccx` to solve. Exit 2 means unresolved; 0 means both local checks passed.

## Can the workbench repeat the brief after an edit?

Ask your agent to import [the bridge](bridge.step), apply [the load case](brief.md) and check both simulation limits on a 6 mm quadratic mesh. Authorize two scoped attempts in the project for a trial and an edited replay. Review the two support patches and the top pad before running.

The [executable example](../../../../../aieng-ui/backend/tests/test_scoped_recipe.py) uses `cae.preview_recipe` and `cae.run_recipe`. It saves the tested checks, deepens the underside recess and previews the saved recipe again. A new preview binds the current geometry, tools and remaining budget. A failed launch consumes one attempt. Invalid setup stops before launch.

| Recess depth | Elements | Loaded-face absolute Uz upper bound | Eligible peak von Mises |
| ---: | ---: | ---: | ---: |
| 7.3 mm | 20,492 | 0.0332787 mm | 36.59 MPa |
| 7.8 mm | 20,418 | 0.0356348 mm | 38.07 MPa |

The [independent checker](check_recipe.py) verified the support nodes, pressure and both measurements from each run. The workflow checked support reactions. Both designs met the two limits on these meshes. These runs used different meshing settings from the global refinement study. They do not settle convergence or verify the edited mass.
