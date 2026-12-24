# Window plate | Keep A for verification

B saves 10.692 g. It clears the nominal displacement limit by 0.000766 mm on the tested mesh. A 1% increase in both loads would consume that margin under a linear model.

| Measurement | [A](A.step) | [B](B.step) |
| --- | ---: | ---: |
| Window width / side ligament (mm) | 36 / 12 | 42 / 9 |
| Mass (165 g limit) | 130.248 g | 119.556 g |
| Peak absolute nodal Uz on each loaded face (0.20 mm limit) | 0.157178 mm | 0.199234 mm |
| Estimated Uz at 101% load | 0.158750 mm | 0.201226 mm |

**Open the projects:** [A.aieng](A.aieng) · [B.aieng](B.aieng) · [Solver inputs and results](results.zip)

Upload each package to a separate new workbench project. Each carries geometry and a proposed load case. The STEP links above carry geometry alone. Give your agent this page and ask:

> Inspect both imported plans without solving. Match the STEP hashes, geometry, material, supports, forces and limits to this page. Stop on any mismatch. Would you replace A? Explain what you can verify and what still needs checking.

**Geometry.** B removes two 55 × 3 × 12 mm strips along the opening. The fixed and loaded faces stay unchanged. Dimensions are in mm.

**Conditions.** Al6082-T6, E 70 GPa, Poisson ratio 0.33, density 2700 kg/m³. Fix translation at X = 0. Apply total forces of 120 N at X = 100 and 60 N at Y = 30 uniformly and simultaneously in negative Z. Both faces share an edge. Use a 4 mm C3D10 mesh target. Check for a +180 N reaction in Z and balanced moments after solving.

**Check the results offline.** The separate ZIP contains CalculiX decks (.inp), fields (.frd, machine headers removed) and force tables (.dat) from repeat runs. In each design both loaded faces reach their peak at the same node, (100, 30, −12) mm. The fixed edge also carries −0.3203 N of the side load. Subtract that from the reported +179.6797 N to recover +180 N. Apply the same correction to moments about the origin.

**Release remains open.** The last row scales both loads to 121.2 and 60.6 N at fixed linear stiffness. The repeat runs reproduced the nominal peaks on one mesh per design. Deck checks confirmed the physical faces and force totals despite mesh revision, mapping and material name warnings. Check mesh refinement and strength before release.

**STEP SHA-256**

```text
A  6c98736b1cf574cc100b933f7646f27c9251565469762d284607e70afdce95bf
B  22c2d4a217654f43b16d9896ff8e18c1274d6bcc492f498ff43eb53bb26d93c3
```
