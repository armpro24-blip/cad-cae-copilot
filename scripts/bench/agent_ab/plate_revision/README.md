# Revise a part by asking twice

Two fresh agent sessions used the standard workbench MCP tool list on revision 2bc7891. Neither operator saw the repository, a modeling script or an example solution. Both could read in-band tool help and supply their own build123d code. A client adapter started a new server per batch and logged tool times. The task included scoped authorization and each operator called the modeling confirmation tool. This was a test of engineering tasks with a configured client, not installation or interactive approval UX.

## Try it

In a fresh project give the agent the first request. Wait for the export before sending the change.

1. Make a centered mounting plate 100 mm wide by 60 mm, thickness 8 mm. Put four 6 mm through holes, one at each corner with centers 10 mm from both adjacent edges. Export [A.step](A.step).
2. Make it 120 mm wide, keep the 10 mm offsets and round just the four outside corners to R3 in plan view. Leave everything else unchanged. Export [B.step](B.step).

In another project try a circular flange, diameter 80 mm, thickness 10 mm, central bore 20 mm. Put six 6 mm through holes equally spaced on a 54 mm bolt circle, first on positive X. No edge treatment. Export [D.step](D.step). Change just the bolt circle to 58 mm and export [E.step](E.step).

## What happened

| Task | Geometry calls | Seconds inside calls | STEP check |
| --- | ---: | ---: | --- |
| Plate A, then B in the same project | 2 builds | 4.14 + 4.10 | Both passed |
| Flange D, then E in the same project | 1 build, 1 parameter edit | 5.53 + 5.14 | Both passed |

The clock from first project creation to the end of the revised modeling call was about 150 s for the plate and 116 s for the flange, including pauses between requests. These single runs exclude final copying and independent verification. They do not measure typical latency.

Both operators corrected local JSON quoting and initially encountered the mandatory CAD guide check. The flange session paused to clarify whether built-in help was permitted. Both received the same clarification. No one supplied geometry instructions beyond the briefs or manually fixed a solid. Operators copied the generated STEP from the project archive, a local filesystem step outside MCP. A separate dry run asking to enlarge the holes prompted a diameter question. It did not test write prevention.

The flange edit moved all six hole axes from radius 27 to 29 mm. Volume, area and bounding box stayed the same. The original comparison reported identical geometry. A separate check found that the plate and flange starter templates replaced an explicit zero fillet radius with a positive default. The operators wrote their own geometry, so the template defect did not affect these files.

## Recheck the exported solids

From this directory with build123d installed (tested with 0.10.0):

```sh
python check.py A.step B.step D.step E.step
```

The checker independently constructs nominal solids, checks validity, spans, center and analytic volume, and subtracts each shape from the other. It uses the same geometry kernel as the modeler. A shifted bore or an equal-volume pattern change can fail even when the overall dimensions look right.

To check undo, preserve the current project, identify the pre-edit snapshot, and obtain approval before restoring a disposable copy. Save the recovered plate as R.step and run the checker on it. In this trial the coordinator restored the earlier snapshot through MCP on a copy. The recovered STEP matched A byte for byte and passed the geometry check. The original B remained unchanged.

The published STEP copies have normalized line endings and trailing whitespace. After the fix, changing the bolt circle from 58 to 54 mm and back through MCP flagged both internal edits. Both new exports passed the checker. Face bounds can miss changes that preserve the same set of boxes.
