# Would a coarse mesh miss an overstressed shoulder?

Both coarse meshes passed the 150 MPa stress limit. Both final local meshes exceeded it. **Withhold acceptance:** the peak kept rising with refinement. Neither value establishes a converged physical peak.

A separate author supplied the [brief](brief.md), [original STEP](original.step) and [edited STEP](edited.step). An operator imported each revision into the same isolated project. The blind agent used the workbench through MCP without the author's script, expected results or hotspot coordinates. It previewed, ran and saved a check, then previewed and replayed it after the shoulder height changed from 18 to 21 mm. It asked no engineering questions.

| Shoulder | 6 mm seed | 2.52 mm local | 1.5 mm local | Final loaded-face displacement bound |
| --- | ---: | ---: | ---: | ---: |
| 18 mm | 91.94 MPa | 140.47 MPa | 183.50 MPa | 0.020201 mm |
| 21 mm | 101.44 MPa | 143.46 MPa | 190.79 MPa | 0.018870 mm |

Each run used `local_hotspot: "seed_plus_two"` and `solver_budget: 3`. The two revisions exhausted the authorized project budget of six attempts. A further preview was blocked. The [recipe and recorded measurements](local_results.json) include mesh checks, per-level costs and the fixed sensitivity criteria. The local fields followed a computed peak. Far-field density was checked, but connectivity could change.

An independent check of all six input decks and raw fields matched support and load assignments, displacement bounds and eligible stress peaks. A uniform 3.2 mm mesh of the edited shoe gave 127.17 MPa at the opposite shoulder corner. Its resolution near the peak was coarser than either local step. The disagreement calls for checking both corners before treating the highest stress as a physical design flaw.

The edited local sequence accumulated 74,040 free degrees of freedom across three solves versus 97,812 for the single uniform comparison. Timings cover different steps, so they cannot establish speedup. The comparison required two launcher attempts outside the recipe after the first monitor failed.

## What happens when several peaks compete?

**All four shoulder corners exceeded 150 MPa when refined together.** In the earlier single-corner fields, the refined peak rose to 190.79 MPa while the other three stayed below 102 MPa. The uniform mesh put all four between 125.59 and 127.17 MPa.

At revision `8dc31f8`, the `competing_peaks` recipe centered up to four disjoint balls on the strongest eligible seed samples, skipping candidates within two radii of a chosen center. Every mesh must cover all samples at or above 90% of its eligible maximum. Both local steps refine all selected sites together. Each site keeps its seed coordinate and 9 mm radius for this case. The mean weights eligible integration-point stresses by their quadrature volumes.

The screen requires at least 16 samples per site per level, peak drift at most 1.5 mm, sampled volume range within 10% of the final volume and mean stress range within 5% of the final mean. Three means above the limit indicate sustained overload. Means within the limit and a final peak above it suggest a singularity if the peak rises at least 10% at each step. Other cases remain inconclusive. The peak limit still applies.

The edited shoe gave these results at 6, 2.52 and 1.5 mm targets, in that order. Sites retain their seed rank. Coordinates are in mm.

| Site and shoulder corner | Peak stress (MPa) | Mean stress (MPa) | Rank |
| --- | --- | --- | --- |
| 1 (24, −18, 21) | 101.44 → 139.92 → 189.09 | 32.99 → 32.11 → 32.15 | 1 → 4 → 2 |
| 2 (−6, −18, 21) | 100.26 → 143.55 → 183.11 | 32.35 → 32.00 → 31.87 | 2 → 2 → 4 |
| 3 (24, 18, 21) | 99.97 → 146.03 → 186.98 | 31.97 → 32.12 → 32.18 | 3 → 1 → 3 |
| 4 (−6, 18, 21) | 98.04 → 143.03 → 190.04 | 31.57 → 31.99 → 31.80 | 4 → 3 → 1 |

The global peak switched corners, moving 45.92 mm. Within each site the largest shift was 1.33 mm, and the mean varied by at most 2.75%. All four sites met the suspected-singularity criteria. This pattern depends on the averaging radius and leaves the physical peak unresolved. The final displacement bound of 0.018747 mm met the limit. Global stress, displacement and peak location all failed the sensitivity checks.

With boundary sizing spreading into the volume, the first refined mesh raised the far-field count from 1,167 to 1,299. The 10% gate stopped it before solving. That trial cost one seed solve (16,356 free degrees of freedom, 3.78 s) and 1.52 s for the rejected mesh. Disabling that propagation on the refined meshes gave 1,166 and 1,126 far-field elements under the same gate.

The fresh three-solve trial used 3,603, 8,303 and 20,430 elements. Its 143,688 cumulative free degrees of freedom exceeded the single-corner study's 74,040. Setup through extraction took 22.13 s across the three levels. The largest observed CalculiX working set was 600 MiB. An independent check of the raw fields matched all twelve site peaks and means.

To reproduce the table, use revision `8dc31f8`. The current [adaptive workflow](../flexure/README.md) joins overlapping balls and uses consistent boundary sizing. Run the same regression from the repository root with Gmsh 4.15.2 and CalculiX 2.23, set `AIENG_RUN_COMPETING_SHOE=1` for `python -m pytest -q -s aieng-ui/backend/tests/test_recipe_hotspots.py::test_competing_shoe`. This authorizes up to three solver attempts in an isolated test project.
