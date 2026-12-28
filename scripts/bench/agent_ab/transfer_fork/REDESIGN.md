# Transfer fork | Keep B for the two specified loads

This decision applies to the linked B project (SHA-256 prefix `063f930c1251`). Recheck any other copy before acceptance.

**B passes the 0.120 mm tip limit and the 180 g cap.** A reaches 0.134849 mm. B reduces the worst vertical movement by 32.6% to 0.090922 mm and adds 0.594 g. The −Y finger under 20/70 N governs both designs.

[A: project](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/redistributed.aieng) · [A: STEP](redistributed.step) | [B: project with both revisions](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/ribbed.aieng) · [B: STEP](ribbed.step) | [Previous limit](LOAD_SPLIT.md) · [Other load splits](OFFSET.md)

**What changed?** B extends the 15 mm depth from X = 52 to 116 mm. Side pockets leave 8 mm and 12 mm webs on +Y and −Y respectively. The pockets recess the slot walls. The 20 mm opening at the top, rear clamp and end faces stay fixed. Mass rises from 178.686 to 179.280 g.

## Which checks decide?

Both models use linear elastic aluminum (70 GPa, Poisson ratio 0.33, 2,700 kg/m³), a fully fixed rear face at X = 0 and uniform downward loads on the vertical ends at X = 120 mm. Gravity is excluded. Each entry bounds the maximum absolute vertical displacement across the quadratic FE face, in mm.

| Load +Y/−Y (N) | Tip | A: 4 → 3 mm mesh | B: 4 → 3 mm mesh |
|---|---|---|---|
| 20/70 | +Y | 0.046281 → 0.046574 | 0.034438 → 0.034658 |
| 20/70 | −Y | 0.134132 → **0.134849** | 0.090537 → **0.090922** |
| 55/35 | +Y | 0.107592 → 0.108106 | 0.075807 → 0.076143 |
| 55/35 | −Y | 0.072482 → 0.072925 | 0.050660 → 0.050936 |

Values rounded to six decimals. All eight solves balance force and moment. Each tip changes by less than 0.65% relative to the coarse mesh, within 5%. The governing peaks occur at nodes. For A at 55/35 N on the coarse mesh, the +Y nodal peak is 0.107587 mm. The quadratic bound covers the space between nodes.

**Sensitivity: reject a 35% increase.** At 27/94.5 N, linear scaling predicts 0.122745 mm on B's −Y tip on the finer mesh. Before fabrication check clamp flexibility, strength, pocket access and corner radii.

## Verify the handoff

1. Import each file into a separate project using its absolute path. Compare each STEP with its archive using `aieng_inspect_package` → `compare_step_to`. Pass the STEP project's ID as `compare_step_to.project_id`. Set `reference_member` to `source` for A and `generated` for B. **B's source is A.** Check the whole solid, including the clamp and both load faces. Mass and overall dimensions alone cannot establish a match. If B differs, withhold acceptance and resolve the mismatch first.
2. In `cae_compare_runs`, set `load_envelope` to component `Uz`, `limit_mm` of `0.120` and the four `run_ids` for that design. For 20/70 then 55/35 N, compare `run_002` → `run_001` and `run_003` → `run_004` in A, `run_005` → `run_007` and `run_006` → `run_008` in B. B retains A's earlier runs. **Run 007 governs**, although the latest summary shows 008.
3. Withhold approval if a required result is missing or stale, or equilibrium is unknown. The solver logs flag the step name and a minimum increment adjustment.
