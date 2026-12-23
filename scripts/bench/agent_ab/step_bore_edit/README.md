# Change four mounting bores in a STEP without model history

[Rotated mount](first/source.step) · [Edited mount](first/revised.step) · [Bracket](second/source.step) · [Edited bracket](second/revised.step)

## Try it with your agent

Give a fresh session one source STEP and the first request. Keep the answers and generator away from the operator. Send the second request after recording the measurements.

1. Measure the four mounting through-holes on the base. Give diameters, both center pitches, clear gaps between adjacent hole walls and the distance between the two opposite base faces in mm. Identify the selected features. Leave the geometry untouched.
2. Enlarge just those holes to 8 mm diameter. Keep their axes and every other feature unchanged. Export a separate STEP and preserve the original. Stop if the targets are ambiguous or the holes are more complex than plain through-bores.

## Blind results

An independent session designed both synthetic inputs. Two other sessions each received one STEP, the requests, scoped authorization and a generic stdio client for the default workbench MCP tools at b6fb677. They could use built-in help. They had no feature history, generator, answer key or repository access.

| Input | Diameter | Axis pitches | Clear gaps | Base thickness | Removed volume |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rotated stepped mount | 6 mm | 102 × 58 mm | 96 × 52 mm | 9 mm | 791.681 mm³ |
| L-bracket | 6 mm | 84 × 46 mm | 78 × 40 mm | 8 mm | 703.717 mm³ |

Both read the imported topology. The mount operator projected axis-point differences perpendicular to the bore axes and divided wall area by circumference to recover the base thickness. The bracket operator used axis positions and parallel faces. Both preserved the source bytes and succeeded on the first geometry call after measurement. The calls took 5.34 s and 5.27 s respectively, excluding reasoning, setup and export.

Each agent wrote its own build123d script through MCP, imported the original solid and subtracted four coaxial cylinders. The operator copied the generated STEP from the project package. No engineer supplied a script, selected faces or repaired the solids. The original STEP is the rollback copy. Generated scripts referenced local inputs, so moving a project may require reconnecting the source. These parts had no prior simulation results.

## What the trial caught

The old feature summary gave 10.7874 mm for a 9 mm bore because it used a world-axis bounding span. It also classified the central 17 mm blind bore as through. Reimporting the original and revised parts after the fix gave the intended axial depths and preserved the 12 mm diameter blind bore and the transverse 20 mm diameter bracket bore. Reimport or refresh recognition for older data.

[Counterbore control](challenge.step): ask for “the distance between the holes” and whether all four can be enlarged without other effects. A third operator listed both pitches (70 and 44 mm), asked which edge gap was intended, and flagged a seat that would narrow from 3 to 2 mm. This was a read-only trial. The revised recognizer leaves the two coaxial segments unclassified instead of treating them as separate through-bores. It cannot certify threads, fit or fastener suitability. Require clarification for stepped, intersecting or potentially threaded features.

## Recheck the geometry

With build123d 0.10.0, run from this directory:

```sh
python check.py first first/source.step first/revised.step
python check.py second second/source.step second/revised.step
```

The checker uses [independent design dimensions](reference.json). It verifies one valid solid, cylinder centers, radii, wall area and axial spans. It checks the removed material against the four annular cuts, tests for added material, and subtracts the expected and returned solids in both directions. Volume tolerance is 0.001 mm³. This checks solid geometry using the same CAD kernel, not identifiers, materials or manufacturing tolerances. Controls with one undersized bore and an extra cut failed as expected.
