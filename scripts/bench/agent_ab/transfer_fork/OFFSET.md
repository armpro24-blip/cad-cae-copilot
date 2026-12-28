# Transfer fork | What if one finger takes the entire load?

**Keep the I-section fork for 90 N under the specified linear static model. Reject unrestricted sharing at 100 N.** Both tip faces must stay within 0.120 mm of vertical movement everywhere. At 90 N the worst split leaves just 0.002371 mm of displacement margin.

[Reopen the project](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/ribbed.aieng) · [Design, material and clamp](REDESIGN.md)

## Why the controlling finger changed

In the two original load cases the −Y finger governed at 70 N. Allowing either finger to take the whole load exposes the more flexible +Y finger. Its web is 8 mm thick versus 12 mm on the −Y side.

| Downward load (+Y / −Y) | Peak on either face, 4 mm mesh | 3 mm mesh | Direct 3 mm solve | Decision |
| --- | ---: | ---: | ---: | --- |
| 90 / 0 N | 0.117176 mm | 0.117629 mm | — | Pass |
| 0 / 90 N | 0.113683 mm | 0.114136 mm | — | Pass |
| 100 / 0 N | 0.130195 mm | 0.130699 mm | 0.130699 mm | Fail |
| 0 / 100 N | 0.126314 mm | 0.126817 mm | 0.126817 mm | Fail |

The 100 N requirement fails because it permits these extremes. A specified split could still pass.

## What would change the 100 N decision?

If the fixture guarantees at least 10 N on **each** finger, the original I-section passes the displacement check. A 5 N minimum still permits failure. Retain the unrestricted rejection until the fixture guarantee is established.

| Minimum per finger | Permitted +Y load | Worst peak, 4 mm mesh | Worst peak, 3 mm mesh | Decision |
| --- | --- | ---: | ---: | --- |
| 5 N | 5 to 95 N | 0.124285 mm | 0.124772 mm | Fail |
| 10 N | 10 to 90 N | 0.118376 mm | 0.118846 mm | Conditional pass |

For each row, the −Y load is the remainder of 100 N. The highest +Y load governs. At the opposite 10 / 90 N split, the fine-mesh peak is 0.115210 mm. The same weighted-average argument applies between the two allowed endpoints. The 10 N minimum leaves about 1.15 micrometres of modelled margin.

## Replay in the workbench

Open the linked project. Ask: “Can either finger carry the entire 90 N while both tip faces stay within 0.120 mm vertically? Check every split on each saved mesh, then repeat for 100 N without solving.”

For a direct check, call `cae_compare_runs` with the project ID and this `load_envelope`:

```json
{"component":"Uz","limit_mm":0.120,"run_ids":["run_007","run_008"],"redistribute_force_n":[0,0,-90]}
```

Repeat with runs 005 and 006 for the coarse mesh. Change −90 to −100 for the higher load. Read the top-level decision and the two predicted endpoints. The archived runs describe the original loads. If the two fields cannot be combined, review the reason before selecting another pair.

For the bounded 100 N check, add `"min_share_fraction": 0.10` inside `load_envelope` for a guaranteed 10% minimum per finger, or use `0.05` for 5%. Omit this field when the minimum is unknown.

## Replay from the saved fields

1. Use revision 1. Pair runs 005 and 006 on the coarse mesh, then 007 and 008 on the fine mesh. Check identical nodes, elements, linear material and fixed rear face within each pair. The two uniform end loads must keep their spatial distributions as their magnitudes change.
2. Read **signed** vertical displacement by node ID from each pair of FRD files. Call the fields U for 20 / 70 N and V for 55 / 35 N. For 90 N on +Y alone use `2V − U`. For 90 N on −Y alone use `(11U − 4V) / 7`. Scale each by 10/9 for 100 N. Combining peak magnitudes would lose location and sign.
3. At every point, any other split gives a weighted average of the two single-sided responses. Its absolute value cannot exceed the larger endpoint magnitude. Check both faces at each endpoint, including between nodes. On each quadratic triangle, bound absolute displacement by the largest absolute Bernstein coefficient: the three corner values and `2 × midpoint value − average of adjacent corner values` for each edge. Here a corner reaches the overall bound for each endpoint.
4. On the fine mesh, node 28 at (120, 10, 0) mm controls the +Y case. Node 6 at (120, −30, 0) mm controls the −Y case. To cross-check, retain the run 008 mesh and restraints, remove loads from the opposite tip and rescale the loaded tip's nodal forces to 100 N total. Two separate CalculiX solves agreed with the predicted vertical field within 0.00000061 mm across 32,009 nodes. Force and moment residuals stayed below 0.0004 N and 0.005 N·mm per component.

The 90 N governing peak changed by 0.000453 mm between meshes. That difference does not bound the physical error. Before relying on the small margin, check clamp flexibility and the actual contact footprint. A changing contact patch invalidates this fixed-load-pattern calculation.
