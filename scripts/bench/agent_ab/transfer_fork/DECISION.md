# Transfer fork | Revision decision

**Keep the 12 mm revision for the specified static deflection and mass limits.** The 5 mm blank exceeded the displacement limit at both tips. This decision covers the specified loads. Strength, fatigue and reserve under higher loads remain open.

[Editable project and three archived runs](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/fork.aieng) · [Revised STEP](fork.step)

## What changed

The fork grew downward from 5 to 12 mm thick. Its top stayed at Z = 0, with a bottom limit of −15 mm. The outline spans X = 0 to 120 mm and Y = −30 to 30 mm. The through-slot stays open from X = 30 to 120 mm between Y = −10 and 10 mm.

Volume is 64,800 mm³. At the specified aluminum density of 2,700 kg/m³, mass is **174.96 g**, leaving 5.04 g below the 180 g limit.

## What governs

Clamp the rear face at X = 0. Apply 55 N downward on the +Y tip and 35 N downward on the −Y tip simultaneously, uniformly over the vertical end faces at X = 120 mm. Use linear elasticity with E = 70 GPa and Poisson ratio 0.33. Omit gravity.

Each tip must stay within **0.23 mm** maximum absolute vertical displacement on both revised meshes. The change from the coarse value must stay within 5% per tip. These limits come from the design brief. The archive alone lacks the acceptance criteria.

| Run | Thickness | Mesh target | +Y tip | −Y tip |
|---|---:|---:|---:|---:|
| 001 | 5 mm | 2.4 mm | 1.71210 mm | 1.17530 mm |
| 002 | 12 mm | 4 mm | 0.126230 mm | 0.0859821 mm |
| 003 | 12 mm | 3 mm | 0.126543 mm | 0.0861338 mm |

The +Y tip governs with 0.103457 mm remaining. Refinement changed the peaks by 0.248% and 0.176%. The support reaction balanced the 90 N total load. Mesh refinement tests numerical sensitivity. Load and material variation remain untested.

## Before reusing this decision

Use the input deck and raw displacements under `simulation/runs/run_00*/`. Check the physical faces and force totals for each revision because face identifiers changed. Read global Uz over all nodes in LOAD_001 and LOAD_002 separately. The older `analysis/computed_metrics.json` reflects run 001.

Hold acceptance if the interface, loads, limits or equilibrium cannot be verified. For a strength decision, establish the actual slot-root radius, material allowable and fixture conditions, then reassess the hotspot.
