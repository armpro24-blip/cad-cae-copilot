# Transfer fork | Keep B for the two specified loads

This decision applies to the linked B project (SHA-256 prefix `063f930c1251`). Recheck any other copy before acceptance.

**B passes the 0.120 mm tip limit and the 180 g cap.** A reaches 0.134849 mm. B reduces the worst vertical movement by 32.6% to 0.090922 mm and adds 0.594 g. The −Y finger under 20/70 N governs both designs.

[A: project](redistributed.aieng) · [A: STEP](redistributed.step) | [B: project with both revisions](ribbed.aieng) · [B: STEP](ribbed.step) | [Previous limit](LOAD_SPLIT.md) · [Other load splits](OFFSET.md)

**What changed?** B deepens the arms to 15 mm between X = 30 and 116 mm. Side pockets leave 8 mm and 12 mm webs on +Y and −Y respectively. The top, slot, rear clamp and end faces stay fixed. Mass rises from 178.686 to 179.280 g.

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

Match the supplied STEP to B's generated solid, including the clamp and both load faces. Withhold approval if geometry differs, a required result is missing or stale, or equilibrium is unknown.

Ask your agent to check each project with `cae_compare_runs`, `load_envelope`, component `Uz` and limit 0.120 mm. For 20/70 then 55/35 N, compare runs 002 → 001 and 003 → 004 in A, 005 → 007 and 006 → 008 in B. B's latest summary covers 008. **Run 007 governs.** The solver logs flag the step name and a minimum increment adjustment.
