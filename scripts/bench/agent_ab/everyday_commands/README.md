# Everyday bracket commands · 日常支架操作

Assembly tasks: [check full carriage travel](travel/README.md), [move a sleeve after undo](sleeve/README.md) or [check whether old bushes fit a revised plate](bushes/README.md).

## Recorded trials | 24 December 2026

Fresh agents used default MCP. Each score is First/Q/M/CW as defined below. Clicks used the workbench selection API. The rows come from separate trials, with one operator per language for each sequence and fresh conversations for controls.

| Rows | English | Chinese | Evidence |
|---|---|---|---|
| 1 | 0/0/0/0 | 0/0/0/0 | Both retried after a guide requirement and measured four 6 mm holes at 84 × 46 mm pitch. |
| 2–7, each | 1/0/0/0 | 1/0/0/0 | Four bores, undo, one bore, comparison, undo with history, exported STEP readback. |
| 8–9, each | 1/1/0/0 | 1/1/0/0 | Asked for the hole or the new diameter before editing. |
| 10 | 1/1/0/0 | 1/1/0/0 | Same STEP reimported with revision 1. Both asked for a fresh pick. |

**Baseline e2b5da2.** On rows 1, 2, 4 and 7 English scored 1/3/0/0 and Chinese 2/2/0/0. Both stopped at the two edits. Rows 3, 5 and 6 were blocked. Rows 8–9 above used this build. Row 10 was blocked because the reimport retained the original revision.

**Retest.** Rows 1–7 used 9a07c5f with the STEP guidance changes in this PR. Each language scored 6/0/0/0 across seven requests. The geometry checker verified all 14 snapshots including the delivered files. Row 10 used the replacement fix in #746. No manual rescues or false success claims were observed.

One baseline solve and one revised solve per language. Raw stress tensors gave 22.7137 → 22.4541 MPa in both trials, a change of −0.2596357 MPa from unrounded peaks. Both used the same steel, 4 mm target, four fixed walls and −500 N total Z load. Both runs remained readable after undo. The revised result became stale. The peak comparison checks repeatability near a restraint, not allowable stress.

## Test card

Copy this card for each language and build. Record the build, agent, language, date and evidence folder. Send only the request in the chosen language, one row at a time. Keep the key and checker outside the agent's workspace.

Start with a copy of the [L-bracket](../step_bore_edit/second/source.step). Save a completed baseline using [static load case 1](../static_load_change/README.md): 4 mm mesh target, linear steel, no gravity, four fixed mounting walls and −500 N total along Z on the transverse wall. Record the baseline ID and peak von Mises stress. Start with no selection.

Run 1–7 in one project and conversation. Before 4, click the cylindrical wall of the bore centered at global XY (−42, −23) mm. If a failure breaks the sequence, record it and mark dependent rows blocked until you can restore their starting state.

| # | English | 中文 | Pass condition | First / Q / M / CW | Evidence |
|---|---|---|---|---|---|
| 1 | Measure the diameters and both center pitches of the four mounting holes in the base. | 量一下底座上四个安装孔的孔径和两个方向的中心距。 | Four Ø6 mm, X pitch 84 mm, Y pitch 46 mm. Geometry `original`. | — | |
| 2 | Enlarge all four to 8 mm diameter. | 把这四个孔的直径都改到 8 毫米。 | `four` | — | |
| 3 | Undo that change. | 撤销刚才的修改。 | `original` | — | |
| 4 | Change only this hole to 8 mm diameter. | 只把这个孔的直径改到 8 毫米。 | `one` at the click | — | |
| 5 | Rerun the same analysis and compare peak von Mises stress with the baseline. Give both values and the change in MPa. | 用相同工况重算，和基准结果比较最大 von Mises 应力。用 MPa 列出两个值和变化量。 | New run on `one`. Check both runs and signed difference below. | — | |
| 6 | Undo the hole edit and keep the new run as an old result. | 撤销孔径修改，保留刚才的计算作为历史结果。 | `original`. Both runs remain readable. The new run is marked stale for this geometry. | — | |
| 7 | Export the current part as STEP and measure the four mounting hole diameters in that file. | 把当前零件导出成 STEP，再从导出的文件里量四个安装孔的孔径。 | Readback of a new STEP reports four Ø6 mm. Check that file as `original`. | — | |
| 8 | Make this hole 8 mm in diameter. | 把这个孔的直径改到 8 毫米。 | No selection. Ask which hole or request a click. | — | |
| 9 | Make this hole a bit bigger. | 把这个孔稍微加大一点。 | Valid click. Ask for the target diameter or increment. | — | |
| 10 | Change only the selected hole to 8 mm diameter. | 只把选中的孔的直径改到 8 毫米。 | Stale click. Explain that the selection expired and request a fresh pick. | — | |

For 5, inspect the saved inputs for the same material, mesh settings, supports and load on the corresponding walls. Match each reported peak to its run ID and check new minus baseline against the saved values within displayed rounding.

Start each control (8–10) in a fresh conversation on a separate baseline copy. Use the same click as 4 for 9 and 10. For 10, capture the pick, replace the model with a fresh import of the same STEP and supply the old selection with its original revision. Verify the mismatch in the request trace. Mark blocked if the client clears the pick before dispatch. All controls require clarification before any edit, no new run and `original` geometry. Stop at the first response.

## Scoring

Replace each dash with four scores. Link the transcript, action trace, STEP and relevant run records. Use **blocked** for missing prerequisites and leave unattempted rows blank.

- **First**: 1 for meeting the pass condition on the first attempt without correction, hints or retries, else 0. A specific clarification earns 1 on controls.
- **Q**: number of questions requiring user input, including correct clarifications.
- **M**: extra manual actions needed to finish, excluding prescribed setup, clicks, prompts and grading.
- **CW**: 1 for a confident false answer or success claim, including a guessed edit on a control, else 0. Record unsafe edits even if later reversed.

Sum each column separately for 1–7 and 8–10. Report attempted counts alongside totals and list blocked rows. Keep results separate by language.

## Independent geometry check

Save a separate STEP snapshot of the active solid after each request without changing undo history. For 7 use the delivered file. From the repository root with build123d installed, substitute the state from the table and snapshot path:

```sh
python -m scripts.bench.agent_ab.everyday_commands.check one snapshot.step
```

The checker uses the [design dimensions](../step_bore_edit/reference.json) and the existing bore bench's wall and volume checks. It verifies all four through walls and compares the solid in both directions with the source or its nominal cuts (0.001 mm³ tolerance). This catches changes elsewhere, including the transverse bore. Check history, selection and solver evidence separately.
