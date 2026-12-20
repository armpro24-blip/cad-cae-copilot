# CAD->CAE Value Demo Runbook

## What moves most under 50 N?

**The free end moves 0.144 mm. The highest stress is near the other end.**
The workbench used the same CalculiX run for both views. [Download the solved beam](assets/cantilever/beam.aieng)
or [watch the 64-second walkthrough](assets/cantilever/walkthrough.gif).

> Make an editable 100 × 20 × 10 mm aluminium beam. Clamp the left end and
> spread 50 N downward across the right end. Ask before solving. Where does
> it move most, and where should I check the mesh before making it thinner?

**1. Check the faces.** This run fixed `@face:face_001` and loaded
`@face:face_002`. The 39 nodal loads add up to 50 N. A new model can have
different face IDs.

<img src="assets/cantilever/load.png" width="420" alt="The beam with its free end highlighted and a downward 50 N arrow"/>

**2. Approve the solve.** The solver waited for the workbench approval
shown below. The automated demonstration clicked Approve after checking
that the project had no solver record or result file yet.

<img src="assets/cantilever/approval.png" width="620" alt="Workbench approval card for cae.run_solver, with Approve and Deny controls"/>

**3. Compare the two ends.** The free tip on the right moves most.
The stress peak is about 3.94 mm from the clamp on the left. The viewer
interpolates colours across CAD vertices. Use the mesh plot and nodal
values to locate the peak.

| Displacement magnitude | von Mises stress |
| --- | --- |
| ![Displacement increases toward the right tip](assets/cantilever/motion.png) | ![Stress is higher near the left support](assets/cantilever/stress.png) |
| 0.14376 mm at the tip | 14.4948 MPa near the clamp |

**4. Decide what to do next.** Refine near the support and compare the peak
on successive meshes before reducing thickness. The material yield strength
of 276 MPa divided by the peak gives about 19. That ratio uses a single
linear static mesh and an ideal clamp. It does not establish a design safety
factor or a permissible weight reduction.

<img src="assets/cantilever/report.png" width="600" alt="Engineering report: nodal stress on the solved mesh, with the highest values near the left support and the scale in MPa"/>

### Verify the recording

The captured run used the deterministic setup below with Al6061-T6,
a 6 mm mesh target, 1,102 quadratic tetrahedra and CalculiX 2.23.
In `results/computed_metrics.json`, look for `load_case_001` and
`value_demo_run_001`. Both viewer fields reported `source: frd` and
`executed_solver_result`. All 1,995 nodal positions and values per field
matched the solver output. This tier establishes execution, not convergence.

The [package](assets/cantilever/beam.aieng) replaces three local path strings.
Its solver input and raw output are unchanged. Run the package checker below
without a solver to inspect it. All six required checks passed. The optional
HTML check warns because `report.generate` saved the report outside the package.

The GIF uses timed crops of the actual workbench and report. Durations are
for reading. To rebuild it from the included captures, run
`python docs/assets/cantilever/compose.py` with Pillow and Segoe UI installed.

## Run it yourself

This is the canonical reproducible value demo for issue #368. It turns one
small, editable CAD model into a real CalculiX solve, real FRD-derived viewer
fields, and a short engineering report.

The goal is not to make a new solver benchmark. The goal is to give every
external MCP agent the same clean, reviewable path through the current product:

```
natural language -> CAD -> face pointers -> CAE setup -> approved solver run -> real fields -> report
```

## Preconditions

- Workbench backend and viewer are running.
- Gmsh is importable in the backend environment.
- CalculiX is configured with a runnable command. On Windows use the conda form:

```powershell
$env:AIENG_CCX_CMD = "conda run -n calculix-env ccx"
```

- The connected agent has read `aieng.agent_readme`, `aieng.guide {topic: "cad"}`,
  and `aieng.guide {topic: "cae"}`.

If Gmsh or CalculiX is missing, stop and record the environment blocker. Do not
claim a successful demo.

## Canonical Packet

The fixed prompt sequence and single-solid CAD fixture live in:

```bash
python aieng-ui/backend/scripts/value_demo_packet.py --format markdown
```

Print only the build123d fixture code with:

```bash
python aieng-ui/backend/scripts/value_demo_packet.py --print-cad-code
```

After running the demo, perform a read-only evidence check on the resulting
package:

```bash
python aieng-ui/backend/scripts/value_demo_packet.py --check-package path/to/project.aieng
```

Use `--format json` for machine-readable output. A blocked result means the demo
is incomplete; do not treat synthetic fallback fields, empty FRD files, or
missing computed metrics as a successful #368 demo.

From an MCP client, call the read-only `aieng.value_demo_check` tool with the
current `project_id` for the same package evidence check.

The fixture is intentionally a simple 100 x 20 x 10 mm single connected
cantilever beam. That shape matches the real-ccx integration test dimensions,
keeps topology selection easy, and avoids introducing assembly/contact failure
modes into the value demo.

## Agent Sequence

1. Create or select a project.

Use `aieng.create_project` with a human name such as `value-demo-cantilever` if
no suitable empty project exists.

2. Build the CAD model.

Call `cad.execute_build123d` with the canonical fixture code, `mode=replace`,
`model_kind=mechanical`, `response_detail=compact`, and `thumbnail=true`.

Required evidence:

- `geometry/generated.step`
- `geometry/topology_map.json`
- `graph/feature_graph.json`
- named part `value_demo_cantilever`

3. Pick face pointers.

Call `aieng.agent_context` and copy the end-face pointers:

- xmin end face -> `FIXED_END`
- xmax end face -> `LOAD_END`

The agent must use copied pointers from the current topology. Do not invent face
ids, and re-read `aieng.agent_context` after any topology-changing CAD edit.

4. Run the approved simulation pipeline.

Prefer the current one-call path:

```json
{
  "project_id": "<project_id>",
  "task_description": "Linear static Al6061-T6 cantilever: fixed support on the copied xmin end face, total 50 N downward load on the copied xmax end face.",
  "material_hint": "Al6061-T6",
  "mesh_size_mm": 6,
  "run_id": "value_demo_run_001",
  "load_case_id": "value_demo_load_case_001",
  "timeout_seconds": 300,
  "overwrite": true
}
```

Tool: `cae.run_simulation_pipeline`.

This tool is approval-gated. The demo recording must show that the workbench asks
for approval before the solver executes.

The `task_description` path invokes `ai_preprocessing.run_ai_preprocessing`,
which needs an Anthropic API key configured in the backend. Without one, the
pipeline fails fast with `code: preprocessing_failed` and the root cause — do
not retry with `task_description`; use the deterministic fallback below.

Fallback if AI preprocessing or the one-call pipeline is unavailable — write
the setup deterministically, then run the remaining stages:

1. `cae.apply_setup_patch` with `create_file` patches for all of:
   - `simulation/solver_settings.json` — `{"solver": "CalculiX", "analysis_type": "static"}`
   - `simulation/cae_imports/parsed_materials.json` —
     `{"materials": [{"name": "Al6061-T6", "elastic": {"youngs_modulus": 68900, "poisson_ratio": 0.33}, "density_kg_m3": 2700, "yield_strength_mpa": 276}]}`
   - `simulation/cae_imports/parsed_boundary_conditions.json` —
     `{"boundary_conditions": [{"id": "bc_fixed_end", "type": "fixed", "target": "FIXED_END", "dof_start": 1, "dof_end": 3, "value": 0}]}`
   - `simulation/cae_imports/parsed_loads.json` —
     `{"loads": [{"id": "tip_load_50n", "target": "LOAD_END", "dof": 3, "value": -50}]}`
     (the value is a TOTAL force distributed over the NSET nodes)
   - `simulation/cae_mapping.json` — bind `FIXED_END` to the copied xmin face id
     and `LOAD_END` to the copied xmax face id
   - `simulation/setup.yaml` — the schema-shaped summary of the same setup
     (material/BCs/loads/mesh + `topology_hash` from `cae.prepare_solver_run`);
     required by the `aieng.value_demo_check` evidence contract
2. `cae.generate_mesh` (if the mesh does not exist yet)
3. `cae.generate_solver_input`
4. approval-gated `cae.run_solver`
5. `cae.extract_field_regions` (uses the newest package FRD when `frd_path` is
   omitted) and `postprocess.refresh_cae_summary`

5. Verify the result is real.

The demo passes only if the package contains:

- `simulation/mesh/mesh.inp`
- `simulation/runs/value_demo_run_001/solver_input.inp`
- `simulation/runs/value_demo_run_001/solver_run.json`
- `simulation/runs/value_demo_run_001/outputs/result.frd`
- `results/computed_metrics.json`
- `results/result_summary.json`

Open the viewer field controls and show von Mises stress and displacement
magnitude. Synthetic fallback fields are a failed demo condition for this issue.

6. Generate the report.

Call `report.generate` or open:

```text
GET /api/projects/{project_id}/report
```

The short summary must cite:

- max displacement with unit and load case
- max von Mises stress with unit and load case
- safety factor when available
- the credibility tier or equivalent evidence statement
- limitations from the report/result summary

## Recording Checklist

- Create project and generate the single connected CAD model.
- Show the 4-view thumbnail or viewer model.
- Show copied fixed/load face pointers from the current topology.
- Show solver approval before execution.
- Show the viewer using real FRD-derived fields, not synthetic fallback.
- Show report output with cited metrics and limitations.

## Optional: the sizing-optimization follow-on

The demo fixture declares its dimensions as UPPER_SNAKE_CASE constants
(`BEAM_LENGTH` / `BEAM_WIDTH` / `BEAM_THICKNESS`), so the natural next request —
"make it lighter while it still meets strength" — runs directly on the solved
project. Confirm the targets first:

```text
cad.list_editable_parameters { project_id }
```

Then sweep one dimension, solving every variant with the real solver:

```json
{
  "project_id": "<project_id>",
  "featureId": "feat_body_001",
  "parameterName": "thickness_mm",
  "range": {"min": 6.0, "max": 10.0, "steps": 5},
  "objective": "min_mass",
  "stress_limit": 276.0,
  "safety_factor": 2.0,
  "mesh_size_mm": 6
}
```

Tool: `opt.sizing_sweep` (approval-gated — it runs N solver executions).

Reference result on this fixture (Gmsh + CalculiX 2.23, quadratic C3D10
elements, allowable 138 MPa). The last column is the closed-form cantilever
stress `σ = M·c/I` — the sweep is expected to track it within a few percent, so
this table doubles as a validation check you can redo by hand:

| thickness | max von Mises | mass | beam theory | agreement | verdict |
|---|---|---|---|---|---|
| 6 mm | 40.45 MPa | 12000 | 41.67 MPa | 97% | feasible — recommended (min mass) |
| 7 mm | 29.66 MPa | 14000 | 30.61 MPa | 97% | feasible |
| 8 mm | 22.86 MPa | 16000 | 23.44 MPa | 98% | feasible |
| 9 mm | 17.86 MPa | 18000 | 18.52 MPa | 96% | feasible |
| 10 mm | 14.49 MPa | 20000 | 15.00 MPa | 97% | feasible — matches the baseline solve |

> **These numbers replaced an earlier table that was ~2.5× too low.** With the
> previous linear (C3D4) default, 6 mm reported 16.69 MPa against a true
> ~41.7 MPa — a *non-conservative* error, stamped `executed_solver_result` with
> no warning. Linear tets shear-lock in bending; the default is now quadratic.
> If you ever see solver output that disagrees with a hand calculation by this
> much, check `mesh_metadata.json` → `element_order` and `accuracy` first.

Every variant must report `solver_executed: true` and credibility tier
`executed_solver_result`; a variant that fails to build or solve is reported
honestly and never recommended. The baseline is untouched unless you pass
`apply_winner=true`, which applies the winning value through the audited
`cad.edit_parameter` path and reports its `regression_diff`.

The 10 mm variant reproducing the baseline's max von Mises is a useful
end-to-end cross-check: it means the sweep's regenerate → mesh → rebind → solve
chain agrees with the single solve the demo already recorded.

## Discharge the "mesh-dependent" caveat

Every result above is qualified by "mesh-dependent until a convergence study is
run". Run it — the tool exists and takes one call:

```json
{
  "project_id": "<project_id>",
  "mesh_sizes": [8.0, 5.0, 3.0],
  "timeout": 600
}
```

Tool: `cae.mesh_convergence`. It solves the same geometry at each size and
computes a Grid Convergence Index (GCI) per metric. Nothing is mutated.

Measured on this fixture:

| mesh size | max von Mises | max displacement |
|---|---|---|
| 8 mm | 14.402 MPa | 0.14341 mm |
| 5 mm | 14.599 MPa | 0.14386 mm |
| 3 mm | 14.721 MPa | 0.14422 mm |

```
apparent_order        1.14
extrapolated_value    14.875 MPa      <- beam theory: 15.00 MPa (99.2%)
gci_fine_percent      1.31%           <- threshold 5%
verdict               converged
```

The Richardson-extrapolated value lands within **0.8% of the closed-form
solution**, and the finest-grid GCI (1.31%) is the honest numerical uncertainty
band on the reported stress. That is what "mesh-converged" is allowed to mean
here — it is discretization uncertainty for *this* metric on *this* geometry,
**not** model validity and not certification. The report says so itself and is
persisted to `analysis/mesh_convergence_report.json`.

## Honesty Boundaries

- Linear static only.
- Sweep rankings inherit every static-analysis limit below; a recommended
  dimension is a starting point for engineering judgement, not a sign-off.
- Mesh-dependent until a convergence study is run — so run it (above). A GCI
  bounds *discretization* uncertainty only; it says nothing about whether the
  model itself is right.
- CalculiX execution and FRD extraction are solver evidence, not certification.
- No physical validation, fatigue, buckling, nonlinear contact, or bolt preload
  is claimed.
- If any stage degrades to mocked, fixture-only, or synthetic data, mark the
  demo as incomplete rather than successful.

## STEP hand-off — what is and is not verified

What leaves this product for another CAD seat is the STEP file, so the file
itself is guarded by `aieng-ui/backend/tests/test_step_interop.py`. Three checks
with deliberately different evidence strength:

| check | what it proves | strength |
|---|---|---|
| ISO 10303-21 structure, read as **plain text** — header/footer, `FILE_SCHEMA` declares AP214/AP203, real `MANIFOLD_SOLID_BREP` + `CLOSED_SHELL` | the file is well-formed and correctly declared | **independent** — no CAD kernel in the loop, so a kernel bug cannot mask a malformed file |
| export → re-import: solids, faces, volume, bounding box | we do not lose geometry | **same-kernel** — runs through the OCCT we exported with |
| part labels present as STEP `PRODUCT` entities, colours as `COLOUR_RGB` + `STYLED_ITEM`, labels restored on import | the engineering meaning survives the hand-off, instead of degrading to anonymous solids | file-level + same-kernel |

Measured on a labelled two-part model: names `base_plate` / `bearing_boss`
appear as `PRODUCT` entities, one `COLOUR_RGB` per part, volume round-trips to
1e-9 relative.

**What this does NOT prove: that SolidWorks / NX / Creo will read the file.**
Only a third-party reader can establish that, and none is in CI. Note that
adding FreeCAD would *not* close this gap — FreeCAD uses the same OpenCASCADE
kernel we do, so it would re-test the same code path. Independent confirmation
needs a genuinely different implementation, done once by hand and recorded as
such.

## Related Validation

The backend real-solver guard is:

```bash
pytest aieng-ui/backend/tests/test_cae_solve_integration.py -q
```

That test skips when Gmsh/build123d/CalculiX are unavailable; on a configured
machine it meshes and solves the same single-solid cantilever dimensions and
asserts positive FRD-derived displacement and von Mises metrics.
