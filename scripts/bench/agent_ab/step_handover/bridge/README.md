# Blind design trial: bridge press frame

The design agent changed geometry twice in response to the CNC screen. Its third design met the displacement limit but left inaccessible sharp corners. A separate review identified the location. The agent then chose a correction that passed both the nominal cutter sweep and displacement checks.

The designer received dimensions, constraints and the unchanged access module, without prior designs or the stock solve. A separate worker built the reference and the common evaluation script. The designer called the screen directly on STL files. This tests feedback-driven design outside the parameter sweep.

## Fixed brief

Remove at least 10% of the mass if possible. Keep peak displacement within 125% of stock, one solid, no sealed void, nominal walls and ligaments at least 3 mm and both feet below z = 6 mm plus the entire raised pad intact. Use a straight 10 mm flat end mill with any of the six signed Cartesian spindle directions and manual reorientation. The starting shape is the supplied bridge blank.

Clamp the two bottom faces and apply a uniform 1,000 N downward force over the 24 by 24 mm raised pad. Linear static aluminium: E = 69,000 MPa, Poisson ratio 0.33, density 2,700 kg/m³.

| Part | Mass (g) | Peak displacement (mm) | Change | Access finding |
|---|---:|---:|---:|---|
| [Stock](stock.json) | 221.36 | 0.008815 | reference | starting blank |
| [Blind selection](final.json) | 180.53 | 0.010602 | +20.27% | screen clear, corner missed |
| [After review](corrected_fea.json) | 186.66 | 0.010358 | +17.50% | nominal sweep matches |

Three solves total. Gmsh 4.15.2, 3 mm target, C3D10 and CalculiX 2.23. Reactions balanced the load. One mesh per design gives no convergence bound. Strength, physical fixturing, tolerances, holder clearance and machine operation remain unverified.

## Why the blind result matters

[Recorded feedback](trace.json) includes the three original STL hashes, witnesses and design changes. The first and second slot floors triggered blocked results. For each reported point a radius 5 mm flat cutter approaching from negative Y could cover the point without positive-volume intersection with the STEP solid. The respective cutter tip centers in mm were (8, 6.7, 11) and (23.500438, 3.5, 36.676628). The sampled placements missed them. This contradicts those specific witnesses, without proving every feature accessible.

The agent switched to open bar grooves and rectangular recesses in the legs. The [blind selection](final.step) is byte-identical to third.step in the trace. All 108 centroids cleared, but at (4.75, 6.25, 6) the same approach test rejected all six directions. The three inside faces at (5, 6, 6) prevent a radius 5 mm cutter from reaching the corner. Centroid sampling missed this area.

The [revision](corrected.step) opens the end cuts across the full width and reduces their depth to 1.5 mm. The [nominal swept strips](corrected.json) reproduced the STEP in both Boolean differences within 0.000001 cubic mm. The correction saves 15.68% of stock mass. It used external feedback and is outside the blind trial.

## Replay

The trace records the original screen. The current screen clears the first design and flags inside corners on the legs of the second and third designs. Both original slot-floor witnesses now clear.

Run the backend screen_cnc_access from app.cnc_access with the binary bytes of first.stl, second.stl and third.stl and the config object in trace.json. Original module SHA-256: 681df79f4f689a0c54ae3e7211a315bc7a048d52c1403e797f54fe62763533d7. The stored STL files preserve the original tessellations. CadQuery 2.7 builders builder.py and build_corrected.py generate the first and selected blind designs and the corrected design in an empty directory. build.py builds the stock and protected volumes with build123d 0.10.0.

For an optional new solve, use a fresh working directory with judge.py, stock.step, protected.step, corrected.step and the saved stock.json. Run python judge.py prepare corrected.step check.json. In check.work run CalculiX 2.23 with ccx -i job and capture stdout as ccx.log. From the parent run python judge.py finish corrected.step check.json --baseline stock.json. Use the same procedure with final.step and a fresh output name for the blind selection.
