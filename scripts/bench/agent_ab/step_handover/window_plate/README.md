# Window plate | Keep A for verification

B saves 10.692 g, but its nominal displacement crosses the 0.20 mm limit when the mesh is refined. Keep A as the reference while both designs await verification.

| Measurement | [A](A.step) | [B](B.step) |
| --- | ---: | ---: |
| Window width / side ligament (mm) | 36 / 12 | 42 / 9 |
| Mass (165 g limit) | 130.248 g | 119.556 g |
| Peak absolute nodal Uz on each loaded face, 4 mm mesh | 0.157178 mm | 0.199234 mm |
| Same check, 2.3 mm mesh | 0.157829 mm | **0.200026 mm** |
| Estimated peak at 101% load, 4 mm mesh | 0.158750 mm | 0.201226 mm |

**Open the projects:** [A.aieng](A.aieng) · [B.aieng](B.aieng)

**Check the evidence:** [A and B at 4 mm](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/results.zip) · [A at 2.3 mm](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/A-refined.zip) · [B at 2.3 mm](https://github.com/armpro24-blip/cad-cae-copilot/releases/download/benchmark-assets-1/B-refined.zip). Extract each archive into a separate folder to avoid overwriting results.

**In the workbench:** Upload each project separately. These packages contain the proposed loads and geometry. The archived results stay in the ZIP files. Ask your agent:

> Inspect both imported plans without solving. Compare the STEP fingerprints, geometry, material, supports, forces, mass and limits with this page. Flag any mismatch. Which requirements still need the displacement fields?

**Replay the archived checks:** [Restore the solver archives](../../../README.md). From the repository root with the backend development dependencies installed, run:

```sh
python -m pytest -q -o "pythonpath=. ../../aieng/src" aieng-ui/backend/tests/test_window_plate_handoff.py -k archived
```

The tests read the four archived cases, check the loaded faces and force balance, and compare the peak absolute Uz on each face with the table. The archives lack a record linking each mesh to its source STEP. Request that record before relying on the revision match.

To inspect saved runs directly in the workbench, open the [transfer fork project and decision](../../transfer_fork/DECISION.md).

**Geometry.** B removes two 55 × 3 × 12 mm strips along the opening. The fixed and loaded faces stay unchanged. Dimensions are in mm.

**Conditions.** Al6082-T6, E 70 GPa, Poisson ratio 0.33, density 2700 kg/m³. Fix translation at X = 0. Apply total forces of 120 N at X = 100 and 60 N at Y = 30 uniformly and simultaneously in negative Z. Both faces share an edge. The plans record a 4 mm target and material name. Check the C3D10 elements and material constants in the decks. Check for a +180 N reaction in Z and balanced moments after solving.

**Check the 4 mm results offline.** The separate ZIP contains CalculiX decks (.inp), fields (.frd, machine headers removed) and force tables (.dat) from repeat runs. Both designs show tied peaks at the field precision along the shared edge: (100, 30, −12) and (100, 30, 0) mm. The fixed edge also carries −0.3203 N of the side load. Subtract that from the reported +179.6797 N to recover +180 N. Apply the same correction to moments about the origin.

**Mesh sensitivity.** At 2.3 mm, A retains 0.042171 mm of clearance after a 0.000651 mm increase in displacement. B reached 0.199782 mm at 3 mm (summary only). At 2.3 mm, the 26,649 C3D10 elements gave 0.200026 mm on both faces. The 0.000792 mm increase from 4 mm exceeds the initial 0.000766 mm margin. For both refined reactions, subtract the fixed-edge load of −0.1566 N from +179.8434 N.

**Release remains open.** The last row scales both forces to 121.2 and 60.6 N at fixed linear stiffness. Deck checks confirmed the physical faces and force totals despite mesh revision, mapping and material name warnings. Establish displacement convergence and check strength before release.

**STEP SHA-256**

```text
A  6c98736b1cf574cc100b933f7646f27c9251565469762d284607e70afdce95bf
B  22c2d4a217654f43b16d9896ff8e18c1274d6bcc492f498ff43eb53bb26d93c3
```
