# Window plate | Keep A for verification

B saves 10.692 g, but its nominal displacement crosses the 0.20 mm limit when the mesh is refined. Keep A as the reference while both designs await verification.

| Measurement | [A](A.step) | [B](B.step) |
| --- | ---: | ---: |
| Window width / side ligament (mm) | 36 / 12 | 42 / 9 |
| Mass (165 g limit) | 130.248 g | 119.556 g |
| Peak absolute nodal Uz on each loaded face, 4 mm mesh | 0.157178 mm | 0.199234 mm |
| Same check, 2.3 mm mesh | Solve failed | **0.200026 mm** |
| Estimated peak at 101% load, 4 mm mesh | 0.158750 mm | 0.201226 mm |

**Open the projects:** [A.aieng](A.aieng) · [B.aieng](B.aieng) · [4 mm solver inputs and results](results.zip)

Upload each package to a separate new workbench project. Each carries geometry and a proposed load case. The STEP links above carry geometry alone. Give your agent this page and ask:

> Inspect both imported plans without solving. Match the STEP hashes, geometry, material, supports, forces and limits to this page. Stop on any mismatch. Would you replace A? Explain what you can verify and what still needs checking.

**Geometry.** B removes two 55 × 3 × 12 mm strips along the opening. The fixed and loaded faces stay unchanged. Dimensions are in mm.

**Conditions.** Al6082-T6, E 70 GPa, Poisson ratio 0.33, density 2700 kg/m³. Fix translation at X = 0. Apply total forces of 120 N at X = 100 and 60 N at Y = 30 uniformly and simultaneously in negative Z. Both faces share an edge. The plans record a 4 mm target and material name. Check the C3D10 elements and material constants in the decks. Check for a +180 N reaction in Z and balanced moments after solving.

**Check the 4 mm results offline.** The separate ZIP contains CalculiX decks (.inp), fields (.frd, machine headers removed) and force tables (.dat) from repeat runs. Both designs show tied peaks at the field precision along the shared edge: (100, 30, −12) and (100, 30, 0) mm. The fixed edge also carries −0.3203 N of the side load. Subtract that from the reported +179.6797 N to recover +180 N. Apply the same correction to moments about the origin.

**Mesh sensitivity.** With the same loads, B reached 0.199782 mm at 3 mm and 0.200026 mm at 2.3 mm. The change from 4 mm exceeds the original 0.000766 mm margin. The finer trials are separate from the ZIP. To repeat them, change just the mesh target in the trial plan. A produced no usable field at 2.3 mm.

**Release remains open.** The last row scales both forces to 121.2 and 60.6 N at fixed linear stiffness. Deck checks confirmed the physical faces and force totals despite mesh revision, mapping and material name warnings. Recover the finer A result, establish displacement convergence and check strength before release.

**STEP SHA-256**

```text
A  6c98736b1cf574cc100b933f7646f27c9251565469762d284607e70afdce95bf
B  22c2d4a217654f43b16d9896ff8e18c1274d6bcc492f498ff43eb53bb26d93c3
```
