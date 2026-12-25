# Transfer fork | A tighter tip limit

**Keep the [I-section fork](ribbed.step) for the specified static checks.** Under the same loads the worst vertical tip displacement fell 32.6%, from 0.134849 to 0.090922 mm. The new limit is 0.120 mm. Mass rose from 178.686 to 179.280 g, leaving 0.720 g below the cap.

[Open the project with both revisions and eight solves](ribbed.aieng) · [Previous STEP](redistributed.step) · [Previous decision](LOAD_SPLIT.md) · [Can either finger carry the full load?](OFFSET.md)

> Ask your agent: “Which revision meets the 180 g and 0.120 mm limits across both load splits? Check the loaded faces, force balance and mesh sensitivity using saved results. Show which run controls.”

## What changed

The agent deepened the arms to 15 mm between X = 30 and 116 mm. It cut 8 mm high side pockets, retaining a central web and two flanges on each arm. The arm carrying up to 70 N has a 12 mm web. The other has an 8 mm web. The top, plan outline, through-slot, rear clamp and two loaded end faces stay fixed.

## Check the decision

Both revisions use linear elastic aluminum (70 GPa, Poisson ratio 0.33, 2,700 kg/m³), a fixed rear face at X = 0 and uniform downward loads on both end faces at X = 120 mm, without gravity. The table shows maximum absolute vertical displacement over each loaded face on the revised quadratic tetrahedral meshes.

| Downward N (+Y / −Y) | Tip | Runs, 4 → 3 mm | 4 mm mesh | 3 mm mesh | Change |
| --- | --- | --- | ---: | ---: | ---: |
| 20 / 70 | +Y | 005 → 007 | 0.034438 mm | 0.034658 mm | 0.64% |
| 20 / 70 | −Y | 005 → 007 | 0.090537 mm | **0.090922 mm** | 0.43% |
| 55 / 35 | +Y | 006 → 008 | 0.075807 mm | 0.076143 mm | 0.44% |
| 55 / 35 | −Y | 006 → 008 | 0.050660 mm | 0.050936 mm | 0.54% |

Runs 001–004 belong to the imported STEP. Match the generated STEP to runs 005–008 before using `cae_compare_runs` with `load_envelope`, component `Uz` and those four run IDs. Run 007 controls. The latest summary describes 008. Each input deck contains its mesh. The standalone mesh matches runs 007 and 008.

The CalculiX logs flag the step name and an adjustment to the minimum increment, although the run records list no warnings. All eight solves completed.

An independent check of the input decks and raw fields confirmed force and moment balance and evaluated the quadratic interpolation across each end face. All changes relative to the coarse mesh met the 5% criterion. This checks displacement on the saved meshes. Before fabrication, review pocket access, corner radii, local stresses and clamp flexibility.
