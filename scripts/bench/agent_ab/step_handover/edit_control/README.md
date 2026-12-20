# When does a lighter tie pass review?

The review recommended deepening a relief from 1 to 3 mm on an aluminium tie
under a 1200 N axial load. The edit saved 3.47% in mass at the cost of 4.79%
more displacement. Both ends stayed intact. This positive control uses a
preselected edit alongside the [blind rejection trial](../pull_fixture/README.md).

| Quantity | Original | Edited | Limit |
| --- | ---: | ---: | ---: |
| Mass (g) | 38.073 | 36.751 | |
| Peak von Mises stress (MPa) | 50.2040 | 50.2096 | 100 |
| Maximum displacement (mm) | 0.034182 | 0.035819 | 0.05 |

The table shows the finest mesh results. Both designs used quadratic tetrahedra
at 4.8, 2.4 and 1.2 mm. The stress difference is smaller than the estimated
mesh uncertainty. The fine-grid convergence index for the edit was 0.2608%
for stress and 0.0804% for displacement. The resulting upper estimates of
50.34 MPa and 0.03585 mm meet the limits. The stress limit includes a safety
factor of two on 200 MPa.

This linear static analysis assumes a fully fixed end and a centred load.
The sampled 6 mm cutter check along both signs of Y and Z excludes fixtures
and tool holders. No physical test was performed.

## Reproduce

Inspect [the saved review](result.json) without solving. To repeat the run,
use the project backend environment with build123d and Gmsh, and a Conda
environment named `calculix-env` with CalculiX. Run each command from a
separate empty temporary directory with the absolute path to [control.py](control.py).

```text
conda run -n aieng311 python -B <absolute-path-to-control.py> --mesh
conda run -n aieng311 python -B <absolute-path-to-control.py> --solve
```

The first command checks geometry, bindings, access and meshes. The second
calls the in-process MCP sizing tool with `verify_edits=true` and writes
`result.json`. It checks that the saved review matches the response and
that the original package stays byte-identical.

Each run used six solves. After correcting the report lookup path, we repeated
the run with identical inputs. Both saved reviews agreed. CalculiX returned
zero on all twelve launches and warned about the step name and minimum static
increment. The result file includes the warning text from the repeat.
