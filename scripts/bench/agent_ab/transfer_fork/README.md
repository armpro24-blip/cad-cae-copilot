# A two-finger transfer fork

**Keep the 12 mm fork for static review.** The 5 mm blank exceeded the 0.23 mm tip limit on both sides. Thickening it downward preserved the top and the slot. The revised fork weighs 174.96 g against a 180 g limit.

[Revision decision](DECISION.md) | [Editable project and three solves](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/fork.aieng) · [Final STEP](fork.step)

[Restore solver archives for local replay](../../README.md)

**Follow-up:** [Would the fork pass if the same 90 N shifted to the other finger?](LOAD_SPLIT.md) Try the revised STEP with a tighter tip limit.

## What the agent had to do

Starting from an empty project, model a sorting fork, check the original section, revise it if needed and export the accepted solid. The operator received a Chinese brief with these requirements:

- Envelope in mm: X from 0 to 120, Y from −30 to 30. Keep the top at Z = 0 and the bottom at or above −15. Start with a uniform thickness of 5. Keep the central through-slot open from X = 30 to 120 between Y = −10 and 10.
- One aluminum solid, E = 70 GPa, Poisson ratio 0.33, density 2,700 kg/m³. Clamp the rear face at X = 0. Apply simultaneous downward forces uniformly over the two vertical end faces at X = 120: 55 N on the positive Y side and 35 N on the negative side. Omit gravity.
- Check maximum absolute vertical displacement separately on each tip. Both must pass on both candidate meshes. Each peak must change by at most 5% relative to the coarser value.

## Measured results

| Run | Thickness (mm) | Mesh target (mm) | Quadratic tetrahedra | +Y tip (mm) | −Y tip (mm) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 001 | 5 | 2.4 | 12,902 | 1.71210 | 1.17530 |
| 002 | 12 | 4 | 5,307 | 0.126230 | 0.0859821 |
| 003 | 12 | 3 | 23,207 | 0.126543 | 0.0861338 |

Refining the mesh changed the two nodal peaks by 0.248% and 0.176%. Independent checks confirmed the exported solid, clear slot, material, restraints, distributed loads, 90 N reaction and both displacement ranges from the raw CalculiX fields. The stress hotspot lies near the sharp slot root on the more heavily loaded side. Assess the actual root radius and fixture before using the stress for strength decisions.

## Where the agent stopped

The first attempt produced the geometry, STEP and three solves. The workbench returned a global displacement magnitude but withheld the individual tip ranges because the solver had truncated a run identifier. After a reader fix, the same operator compared the saved runs through the default tools and completed the decision without another solve. The published project retains the original solver inputs and outputs.

## Published copy

The workbench rebound all three faces to the final geometry. The copy removes local paths, adds the signed tip readings extracted from run 003 and records the three raw result files in the standard evidence index. The earlier catalog remains in `results/legacy_evidence_catalog.json`. [#737](https://github.com/armpro24-blip/cad-cae-copilot/issues/737) tracks the difference between the two index formats.