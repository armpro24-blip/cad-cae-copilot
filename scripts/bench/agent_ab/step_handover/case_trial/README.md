# Which load governs each side of a post?

A 100 N force in X controls the east side. An 80 N force in Y controls the
north side. Applying both at once pushes the whole post past the example
displacement limit of 0.04 mm, even though each force alone stays below it.

| Load | East peak (MPa) | North peak (MPa) | Whole peak (MPa) | Maximum displacement (mm) |
| --- | ---: | ---: | ---: | ---: |
| X | 13.8254 | 3.3880 | 16.5204 | 0.032250 |
| Y | 2.6995 | 10.9629 | 13.0561 | 0.025795 |
| X and Y together | 15.6228 | 13.1631 | 28.7399 | 0.041913 |

Both sampled regions stay below the example 20 MPa stress limit even under
combined loading. Check `whole_part` for exceedances outside those regions.
These limits are trial inputs. The single 3 mm mesh gives a screen only.
Peak stresses may depend on the ideal fixed end and mesh resolution.

## Specify the loading

In `cae.analyze_step`, keep `load: [X, Y]` for simultaneous forces. For separate
solves, replace `load` with `load_cases: [{name: "X", load: X}, {name: "Y", load: Y}]`.
Supply the required names in `expected_cases`, the limits in `allowable_mpa`
and `displacement_limit_mm`, and named `regions` with closed `min_mm` and
`max_mm` boxes in undeformed coordinates. See [the requests](compare.py).

Each region reports the case closest to or furthest above its limit by ratio,
plus separate stress and displacement maxima. Margins equal limit minus value.
Missing cases, failed solves, stale evidence or empty regions block a complete
screen. Exact duplicate loads can share a checked result within one request.
The active setup reflects the last case. For the full comparison, follow
`resources.results.step_load_cases` in the package manifest.
[Review the exported example](../package_audit/README.md#repeat-with-a-named-case-export).

## Reproduce

The 12 by 12 by 48 mm Al6061-T6 post has a fixed base and forces on its top.
[Separate calls](reference.json) and [named MCP cases](comparison.json) agree
at the recorded precision for all three loads, including regional node counts
and displacement maxima. Each mesh had 2,007 elements with Gmsh 4.15.2.

With the backend environment active, build123d and Gmsh installed, and
CalculiX in the Conda environment `calculix-env`, run each command in a
different empty temporary directory. Each uses three solves.

```text
python -B <absolute-path-to-run.py> --reference
python -B <absolute-path-to-compare.py>
```

The comparison reads the committed reference beside the script. The first
command writes a fresh reference in the working directory for inspection.
