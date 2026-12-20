# Which pull fixture should we keep?

**Keep the stock geometry for further analysis.** Two lighter profiles failed
the stiffness screen. The third met the nominal limits, but neither it nor the
stock had a verified stress result. No weight saving was accepted.

## Blind brief and results

The designer received the stock dimensions, protected ends, material, load,
limits, cutter and solve budget before choosing a shape. The 80 by 32 by
24 mm aluminium block carries a distributed 6 kN axial pull. The opposite end
is fully fixed. Both end faces and the first 5 mm of material at each end must
remain intact. The limits are 0.015 mm displacement and 60 MPa von Mises stress.

The agent chose symmetric side cuts with 10 mm blend radii. The table shows
the last solved grid for each design. The two early rejects have only coarse
results. Mass comes from STEP volume at 2,700 kg/m³.

| Cut per side | Mass (g) | Displacement (mm) | Peak (MPa) | Solves | Decision |
|---|---:|---:|---:|---:|---|
| Stock | 165.888 | 0.008970 | 13.52 | 3 | Stress GCI 34.84%, peak on the restraint |
| 12 mm | 85.531 | 0.028428 | 35.24 | 1 | Reject on displacement |
| 7 mm | 116.172 | 0.015167 | 19.78 | 1 | Reject on displacement |
| 4 mm | 135.821 | 0.011880 | 16.21 | 3 | Hold for mesh review |

The [eight recorded solves](result.json) used quadratic tetrahedra with
8, 5 and 3.2 mm target sizes. The 4 mm cut shifted the peak between sides.
Both convergence checks failed. Its coarsest minimum scaled Jacobian was
0.0065, so check that mesh before spending more solves. The fully fixed
end also needs a defensible model of how the fixture is held.

The trial checked the protected volumes, end areas and open through cuts
before solving. A separate [replay](replay.py) checked sampled tool access
and applied the production decision rules to the recorded results. The
6 mm cutter needs enough reach for 24 mm of stock. Fixture and holder
clearance remain outside this check.

## Use the production check

In the existing `opt.sizing_sweep` tool, set `verify_edits: true` for a
single editable dimension with `objective: min_mass`. Supply `density`
in kg/m³, `mesh_size_mm`, `stress_limit` in MPa, `safety_factor`,
`displacement_limit` in mm and `cnc_access`. Leave `apply_winner`,
`refine_boundary` and `verify_convergence` disabled.

This mode checks the baseline first and stops on a suspect peak. It uses
up to three grids per design, 90,000 elements per grid and twelve solver
calls per review. It compares geometry signatures on protected faces.
It requires converged stress and displacement within limits including
the estimated grid error. Review the rejection reasons and margins in
`edit_review`. The MCP response names the project-side JSON record in
`review_file`. No candidate is applied.

A separate live MCP check stopped after one stock solve and preserved the
package byte for byte. The blind trial explored alternatives independently
to test the rejection cases. The passing recommendation path has synthetic
test coverage. A successful real edit remains to be demonstrated.

## Reproduce

Use the backend environment with CadQuery, Gmsh and CalculiX configured.
From an empty temporary directory, run `python /path/to/replay.py` to
rebuild the shapes and review the archived observations without a solve.
Use `python /path/to/trial.py --mesh` for mesh preflight. Use `--solve`
in a fresh directory for a new trial with a ten-launch cap. Set
`AIENG_CCX_CMD` if the solver is outside PATH.
