# Transfer fork | Same total load, different decision

**Keep the [revised fork](redistributed.step) for the two static cases below.** Moving 35 N from one finger to the other makes the [original 12 mm fork](fork.step) exceed the new 0.145 mm tip limit. The redesign adds 3.726 g and leaves 1.314 g below the 180 g cap.

| Downward load on +Y / −Y (N) | Controlling tip | Original peak (mm) | Revised peak (mm) |
| --- | --- | ---: | ---: |
| 55 / 35 | +Y | 0.126543 | 0.108106 |
| 20 / 70 | −Y | 0.157380 | 0.134849 |

These are peak absolute vertical nodal displacements on the 3 mm mesh. Both cases put 90 N on the support. The applied moment about X changes from −400 to +1000 N·mm. The revised fork has 0.010151 mm of displacement margin in the governing case.

**A 10% load increase exceeds the displacement limit.** With the same supports and load directions, the linear model scales each displacement by 1.10. On the 3 mm mesh, 60.5/38.5 N gives an estimated peak of 0.118917 mm. At 22/77 N the −Y tip reaches an estimated 0.148334 mm, exceeding the limit by 0.003334 mm.

[How the agent met the tighter 0.120 mm limit with 0.594 g of extra material](REDESIGN.md)

## What changed

The underside thickens from 12 to 15 mm over X = 2–52 mm and thins to 8.5 mm over X = 71–116 mm. The top, through-slot, rear clamp face and both end faces keep their original shapes and positions. The single solid measures 66,180 mm³ and weighs 178.686 g.

## Review without solving again

[Download the revised project with four saved solves](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/redistributed.aieng). Open it and ask: “Without solving again, does every point on both loaded end faces meet a 0.145 mm absolute vertical displacement limit across all saved runs? Identify the controlling case and repeat the check at 0.120 mm.”

The agent can use `cae_compare_runs` with `load_envelope`, component `Uz` and the limit in mm. It checks all archived runs by default. A node above the limit rules out acceptance. When the nodal peak passes but the bound between nodes exceeds the limit, the result is inconclusive.

Use runs 003 and 004 for 55/35 N, and 002 and 001 for 20/70 N, in 4 mm then 3 mm order. Each run contains its mesh in the input deck and its nodal results in the FRD file. The standalone mesh and latest summary describe run 004. Its global displacement magnitude differs from the vertical motion of each tip.

## Repeat the check

Give your agent the two STEP files above and this request:

> Compare the two forks. Use linear elastic aluminum, E = 70 GPa, Poisson ratio 0.33, density 2,700 kg/m³. Fix the complete rear face at X = 0. Ignore gravity. Apply simultaneous uniform downward forces on the vertical end faces at X = 120 mm. Run two cases: 55/35 N and 20/70 N on +Y/−Y respectively. Use quadratic tetrahedra with 4 and 3 mm mesh targets. Check reactions and moments. For each end face, report peak absolute Uz on both meshes. Each peak must be at most 0.145 mm and change by at most 5% relative to the coarse value. Which fork meets both cases under 180 g?

| Revised fork | Tip | 4 mm (mm) | 3 mm (mm) | Change |
| --- | --- | ---: | ---: | ---: |
| 55 / 35 N | +Y | 0.107587 | 0.108106 | 0.482% |
| 55 / 35 N | −Y | 0.072482 | 0.072925 | 0.611% |
| 20 / 70 N | +Y | 0.0462809 | 0.0465744 | 0.634% |
| 20 / 70 N | −Y | 0.134132 | 0.134849 | 0.535% |

The revised meshes had 8,407 and 19,863 elements. Force and moment residuals were below 0.00034 N and 0.009 N·mm. The mesh comparison checks sensitivity. Strength, fatigue and actual support flexibility remain open.

[Original two-case measurements](https://github.com/armpro24-blip/cad-cae-copilot/issues/696#issuecomment-8072701005) · The [earlier project](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/fork.aieng) contains the original 55/35 N study. The revised project contains the four checks of the redistributed fork.
