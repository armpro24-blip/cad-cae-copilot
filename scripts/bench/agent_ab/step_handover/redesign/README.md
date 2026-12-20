# Can you cut mass when a thinner plate fails?

At 100 N the [7 mm plate](../t7.json) deflected 0.726 mm, above the 0.65 mm limit. An agent kept the outer layers and removed material between them. The redesigned plate weighed **52.67 g instead of 101.24 g**. An independent finer mesh predicted **0.622 mm**.

## Give the agent a goal, not a shape

Start with [the 8 mm plate](../t8.step) and [the protected material](protected.step). Give a shell-capable agent with build123d and Copilot this brief:

> Minimize mass by removing material. Keep the two 5 mm end zones and the full-height ring from radius 6 to 9 mm around the hole. Keep one solid, no enclosed voids and at least 2 mm nominal walls and ligaments. Choose the shape yourself. Screen by geometry and bending stiffness before spending a solve. Export a new STEP and keep the original.
>
> For the best candidate, use cae.analyze_step with a 3 mm target. Fully fix the x=0 end. Apply 100 N total uniformly along negative Z over the x=120 mm end. Use linear static aluminium, E=69000 MPa, Poisson ratio 0.33, density 2700 kg/m³. Maximum displacement magnitude must stay within 0.65 mm. Report mass, displacement and mesh warnings.

## Reject invalid edits before meshing

From this directory with build123d (tested with 0.10.0), run:

```sh
python check_removal.py ../t8.step copilot.step protected.step
```

Replace the middle file with a candidate. For another part, supply its stock and required material as separate STEP files in the same coordinates. The checker requires a smaller single solid with no added volume and no missing protected material within the specified volume tolerance. Try [the thinner plate](../t7.step) as a negative control: it removes 541.37 mm³ from the protected zones. The checker rejects enclosed voids by requiring a single shell on the candidate. A sealed 400 mm³ pocket used to pass this check. Open pockets and the through-hole remain valid. Check minimum wall thickness separately.

## Why this worked

The top and bottom layers contribute most to bending stiffness. In the straight section, removing the middle 4 mm over 36 mm of width saves 45% of cross-sectional area while retaining 88.75% of the original second moment of area about the bending axis. A central 4 mm web connects the two 2 mm layers. The flanges narrow near the loaded end where bending moment falls.

| Candidate | Mass (g) | Reduction | Peak displacement (mm) at 3 mm target |
|---|---:|---:|---:|
| [Original](../t8.step) | 101.24 | — | [0.487887](../t8.json) |
| [Shell only](native.step) | 57.22 | 43.48% | 0.593690 |
| [Shell + Copilot](copilot.step) | 52.67 | 47.97% | [0.619200](copilot.json) |

Two independent agents used the same brief and one CalculiX solve each. Both chose open I-sections. The Copilot agent used build123d for design and the local MCP handler for analysis. Both designs passed the geometry check. One pair of designs cannot establish which tool produces lighter parts.

Copilot warned that the 3 mm mesh could underresolve the thin walls. A separate Gmsh mesh with a 1.3 mm target and 46,074 quadratic tetrahedra gave 0.621543 mm in CalculiX 2.23. The support reaction balanced the 100 N load. The change was 0.38%. This supports a preliminary displacement pass under the ideal clamp. Mesh convergence, strength, fatigue and manufacturability remain unverified.

## Follow-up: another 2.76 g for less displacement margin

The [lighter candidate](lighter.step) has a 3 mm web. Its flanges taper from x = 58 mm to a width of 9 mm at x = 115 mm. It passed the same geometry checks. A variable-section beam estimate added 0.01515 mm of bending and 0.00494 mm of shear displacement to the previous refined result. That predicted 0.64164 mm and justified one additional solve.

The [screen and Copilot result](lighter.json) show 49.91 g and 0.644056 mm on 44,625 quadratic tetrahedra at a 1.3 mm target. This separate follow-up used the earlier design as input and is outside the paired comparison. The remaining 0.005944 mm margin is less than 1% of the limit. The solver workflow flagged thin walls. The earlier design retains more displacement margin.

### Independent mesh check

A second CalculiX 2.23 solve of the same lighter STEP used a 1.0 mm mesh target, 103,187 quadratic tetrahedra and 178,218 nodes. With the same clamp and distributed 100 N load, the support reaction balanced the applied force. Maximum displacement rose by 0.0876% to 0.6446204 mm, leaving 0.00538 mm below the limit. Both meshes meet the displacement criterion. Two meshes give no error bound, and the strength of the part remains unverified.

## How much mass buys extra displacement margin?

At 100 N the lighter design passes. If the same load rises to 105 N, its predicted displacement exceeds 0.65 mm. The agent chose to add 6.87 g to keep a reserve in this extra scenario. It widened the central web from 3 to 6 mm and kept both flanges at full width until x = 80 mm instead of 58 mm. They taper to 10 mm at the end pad.

| Design | Mass (g) | Solved at 100 N (mm) | Predicted at 105 N (mm) |
|---|---:|---:|---:|
| [Lighter](lighter.json) | 49.91 | 0.644056 | 0.676259 |
| [Balanced](balanced.json) | 56.78 | 0.599178 | 0.629137 |

Both rows use a 1.3 mm mesh target. The predictions scale displacement linearly with force under unchanged conditions. The [balanced STEP](balanced.step) retains the protected material and removes 43.9% of the original mass.

The [beam screen](screen_balanced.py) compares six geometries using bending and approximate shear changes relative to the lighter result. Moving from 55.45 to 56.78 g reduced predicted displacement at 105 N by 0.0049 mm. Another 1.13 g saved only 0.0028 mm. The agent chose the middle of those three for the only new solve. Its predicted 100 N displacement was 0.60490 mm. The solver returned 0.599178 mm on 52,427 quadratic tetrahedra. The estimates guide selection but cannot establish an optimum. Thin-wall accuracy remains unverified. This screen addresses displacement only.

Run these commands from this directory with build123d 0.10.0 and an unused output path:

```sh
python screen_balanced.py
python build_balanced.py ../t8.step rebuilt.step
python check_removal.py ../t8.step rebuilt.step protected.step
python load_screen.py lighter.json balanced.json --loads-n 100 105
```

The last command reads saved results. It does not solve the rebuilt part.
