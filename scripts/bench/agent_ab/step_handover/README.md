# Can we make this bracket lighter?

A 7 mm plate is too flexible at 100 N. At 80 N the same plate is predicted to meet the displacement limit and save 12.5% of the mass. Try the change of load in a fresh conversation, without solving again.

## Try it with one solve

Save [the 7 mm STEP](t7.step) locally. After [setup](../../../../INSTALL.md), give your agent its path and this request:

> Use CAD/CAE Copilot cae.analyze_step in a new project for this STEP. Check the dimensions in mm. Fully fix the −X end. Distribute 100 N total in −Z uniformly over the +X end. Use linear static aluminium with E = 69000 MPa, Poisson ratio 0.33 and density 2700 kg/m³. Set a 3 mm mesh target. Show the faces and maximum displacement magnitude. Does it meet 0.65 mm? Save the analysis record.

Give a fresh agent the resulting project package, or use [the recorded response](t7.json) to skip the solve:

> Only the force changes to 80 N. From the record alone, does this plate now meet the same limit? Show the evidence and distinguish predictions from solved values. What warning applies to peak stress?

**What to check.** The two end faces each measure 280 mm². The solved displacement is 0.726434 mm. For this linear model with unchanged restraints and load distribution, multiply by 80/100 to predict 0.581147 mm. The peak stress lies near the ideal clamp. Copilot flags it as potentially singular, so do not use it as a converged stress.

## Compare all three thicknesses

The supplied plate is 120 by 40 mm with a 12 mm through-hole centred at (75, 20) mm. Only the top surface moves. The bottom stays at z = 0. Choose the lightest of these three options with maximum displacement at most 0.65 mm.

| STEP | Mass (g) | Shell at 100 N (mm) | Copilot at 100 N (mm) | Copilot scaled to 80 N (mm) |
|---|---:|---:|---:|---:|
| [8 mm](t8.step) | 101.237 | 0.488051 | [0.487887](t8.json) | 0.390310 |
| [7 mm](t7.step) | 88.582 | 0.726681 | [0.726434](t7.json) | 0.581147 |
| [6 mm](t6.step) | 75.928 | 1.151088 | [1.150489](t6.json) | 0.920391 |

At 100 N only 8 mm passes. At 80 N, 6 mm still fails. The 7 mm option saves 12.65 g.

## What the pilot tested

Two agents started with the same synthetic 8 mm STEP and the same shell access. Both trimmed the plate using build123d. One used Gmsh and CalculiX directly. The other called the local Copilot MCP handler at d8af253 for each thickness. Both used quadratic tetrahedra with a 3 mm target on independently generated meshes. Each JSON file contains the corresponding request and result with a portable STEP filename, plus mass and Gmsh version.

Two new agents each received only their own group’s retained working files, including scripts and solver inputs. Both recovered the setup, checked the nodal loads and selected 7 mm at 80 N without a new solve. Each group needed a Windows temporary-path adjustment during setup. This single paired case established no comparative advantage in accuracy, handover or cost. It used one mesh setting per design and tested displacement only.

**[What if the load stays at 100 N?](redesign/README.md)** Let the agent change the structure instead of reducing thickness.

[Can the agent redesign a round pedestal under a lateral load?](pedestal/README.md)

[Blind bridge trial: what did the cutter screen miss?](bridge/README.md)

[Blind ribbed bracket: first candidate under eccentric loading](ribbed_bracket/README.md)
