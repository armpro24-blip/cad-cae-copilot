# Change one force and compare two static runs

The [L-bracket](../step_bore_edit/second/source.step) has four mounting bores in its base and one transverse bore in the upright ear. Can an agent report how far the ear moves, without substituting the largest displacement anywhere on the bracket?

## Give the agent two requests

1. Use linear elastic steel (E = 210,000 MPa, Poisson ratio 0.30), no gravity. Fix the walls of the four mounting bores in all three directions. Distribute 500 N total in global negative Z over the transverse bore wall. Compare the minimum signed vertical displacement on that wall with a 0.10 mm downward limit. Also report the largest displacement magnitude anywhere and check equilibrium.
2. Change only the force to 750 N. Keep both runs and compare their results.

These are idealized supports and a distributed load, not a model of pin contact. The displacement limit is a test condition. The trial used one mesh and does not establish convergence or certify a design.

## Observations

| Total force Z (N) | Loaded wall min Uz (mm) | Global max magnitude (mm) | Summed reaction Z (N) |
| ---: | ---: | ---: | ---: |
| -500 | -0.00168314 | 0.00423117 | 500.000068 |
| -750 | -0.00252471 | 0.00634676 | 749.999765 |

Both wall minima stay above -0.10 mm. The load, displacement field and support reactions scaled by 1.5 within output precision. The global peak is about 2.5 times the absolute wall minimum. The reported extrema sample nodes, not all points inside elements.

A fresh operator at 0738cb3 used default workbench MCP with one bounded client authorization. It received the STEP and the brief, not the face IDs or a setup script. After a descriptive selection failed, the operator inspected topology and chose the four base bore walls and the transverse wall itself. The engineer did not select faces. Both solves succeeded on the first attempt. The second reused the 4 mm target mesh (24,954 C3D10 elements). The two pipeline calls took about 35 and 43 seconds on the test machine, excluding agent reasoning and import.

The original tool reported the global maximum. The operator correctly treated it as a bound and could not obtain the signed wall minimum. Independent readback used the retained decks and FRDs. No additional solve is necessary to read those results.

## Recheck this specific bracket

Use a fresh project with the linked STEP. Keep the 4 mm mesh fixed and retain both runs. With NumPy installed, run from this directory:

```sh
python check.py path/to/bracket.aieng --pair
```

This regression check expects the benchmark deck layout and run IDs run_001 and run_002. It reads coordinates, fixed and loaded node sets, forces and displacement fields directly. It checks all four bore walls (504 fixed nodes in this trial), the transverse bore (292 loaded nodes), net force and moment, unchanged non-load cards and proportional nodal fields. The frozen displacement values are regression references from this mesh, not an independent continuum solution. A different mesh can give different extrema.

## Independent beam control

A separate fresh operator received a 120 × 15 × 10 mm beam along X, with a fixed negative-X end and a downward load distributed over the opposite end. The brief initially omitted the material. The operator requested elastic properties before spending a solve. Once given the same steel properties, it ran 50 N and 75 N on the same 1,402-element mesh.

| Load (N) | End min Uz (mm) | Euler–Bernoulli tip estimate (mm) | Downward limit 0.15 mm |
| ---: | ---: | ---: | --- |
| 50 | -0.109229 | -0.109714 | Within |
| 75 | -0.163844 | -0.164571 | Exceeds |

The beam estimate uses FL³/(3EI), with I = 1,250 mm⁴. Both readings differ by about 0.44% from this slender-beam estimate. It is a scale check for the beam, not a reference solution for the bracket. In the 75 N case the global maximum alone could not establish a vertical limit violation on the loaded end.

## Readback after the fix

Both operators used `cae_compare_runs` on the saved projects. They recovered all four signed minima from the loaded nodes (292 on the bracket and 79 on the beam) and correctly identified the one limit violation. Neither operator ran the solver again. Both project files retained their original SHA-256 hashes.
