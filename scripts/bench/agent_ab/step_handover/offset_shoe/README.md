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
