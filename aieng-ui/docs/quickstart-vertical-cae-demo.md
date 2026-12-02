# Quickstart: Vertical CAE MVP demo

A 60-second entry point to the workspace's end-to-end CAE flow. For the full
walkthrough see [`../../docs/demo-vertical-cae-workflow.md`](../../docs/demo-vertical-cae-workflow.md).

---

## What the demo proves

A single pytest exercises the full vertical CAE workflow through the
`aieng-ui` runtime REST API:

> evidence read → preflight plan → approval-gated external CalculiX run →
> FRD scalar extraction → computed-metrics write-back → summary refresh →
> evidence-backed report

A separate integration test (skipif) verifies real FreeCAD/Gmsh mesh generation:

> geometry ZIP unpack → FreeCAD/Gmsh mesh → `.inp` → `mesh_metadata.json` →
> atomic write-back → `completed`

The test confirms that an agent (or human caller) can drive a real solver
adapter through an approval gate, parse real per-node DISP and S fields
from CalculiX FRD output, and have the resulting scalar extrema land
inside a `.aieng` package — without bypassing any honesty boundary
(`converged: null`, explicit `limitations` array, no physical
correctness claim).

---

## Run it

One command, from a clean Python environment:

```powershell
cd /path/to/cad-cae-copilot\aieng-ui\backend
python -m pytest -c NUL tests/test_api.py::test_vertical_cae_workflow_end_to_end -v
```

Expected success signal:

```text
tests/test_api.py::test_vertical_cae_workflow_end_to_end PASSED
```

No FreeCAD installation, no `ccx` executable, and no network are required.
The test patches `shutil.which` and `subprocess.run` so the CalculiX
subprocess adapter exercises its real code path against a synthetic FRD
fixture.

---

## What is real

| Capability | Real |
|-----------|------|
| Runtime tool registry and `POST /api/runtime/runs` orchestration | ✅ |
| Approval gate (`cae.run_solver` pauses at `awaiting_approval`) | ✅ |
| External CalculiX subprocess adapter (`subprocess.run`, shell=False, timeout) | ✅ |
| Pure-Python CalculiX FRD text parser (DISP + S → max displacement, max von Mises) | ✅ |
| Atomic `.aieng` ZIP rewrite (temp file + `shutil.move`) | ✅ |
| Audit/event timeline (`run_started → tool_started → approval_required → tool_succeeded → run_completed`) | ✅ |
| Pre-processing, simulation-run, and post-processing summaries | ✅ |
| Schema-version drift warning surfaced through `aieng_bridge` | ✅ |

## What is mocked or limited

| Capability | Status | Why |
|-----------|--------|-----|
| `ccx` executable | Patched | `shutil.which` returns `/fake/ccx`; `subprocess.run` writes a fixture FRD |
| `.inp` input deck | Pre-built fixture inside the test package | No mesh-to-deck generator exists yet |
| Mesh generation | **Real when FreeCAD available** | `cae.generate_mesh` runs FreeCAD+Gmsh macro; writes `simulation/mesh/*.inp` + `mesh_metadata.json`. Returns `error/freecad_unavailable` when FreeCAD missing. |
| Binary FRD | Not supported | UTF-8 text FRD only |
| VTU / ODB parsing | Not supported | Only CalculiX FRD scalar extraction |
| Field visualization | Honest labeling | FRD real data → "FRD real data" or "FRD data exists, but geometry coordinates may be inconsistent"; synthetic → "Synthetic preview, not for engineering decisions" |
| Convergence claim | Explicitly avoided | `converged: null` in `solver_run.json`; exit code alone is not reliable evidence |
| Physical correctness | Not validated | No experimental correlation, mesh convergence study, or independent validation |

---

## Honesty boundary (repeated, on purpose)

- **AIENG is not a solver.** External CalculiX is invoked as a subprocess by the workbench runtime; the result is treated as evidence, not as a validated claim.
- **AIENG is not a CAD kernel.** Geometry edits happen in FreeCAD via the workbench bridge, not inside the evidence layer.
- **FRD parsing is scalar extraction only.** Max displacement and max von Mises are computed from per-node DISP and S fields; full-field post-processing is not implemented.
- **Mesh generation is real when FreeCAD is installed.** Otherwise `cae.generate_mesh` returns honest `error/freecad_unavailable`; no fake success.
- **No physical correctness validation.** Setup readiness is artifact-presence; result extraction is numerical without correlation.
- **Convergence is unknown unless reliable evidence exists.** Exit code 0 is not evidence; `converged` stays `null`.

---

## Where each monorepo component fits

| Component | Role in this demo |
|------|-------------------|
| [`aieng`](../../aieng/README.md) | `.aieng` package format; CAE artifact detection; pre/post/run summaries; FRD scalar extractor; canonical `schema_version` constants. |
| [`aieng-ui`](../README.md) | Runtime tool registry; approval gate; external CalculiX adapter; artifact write-back; audit/event timeline. |
| [`aieng-ui/backend`](../backend/MCP_SETUP.md) | Active agent-facing MCP server; external agents drive the same runtime tools. |

The former FreeCAD MCP bridge is retained at
[`legacy/aieng-freecad-mcp/`](../../legacy/aieng-freecad-mcp/LEGACY_NOTICE.md)
for compatibility/reference, not as a required sibling repository.

---

## Deeper docs

- [Vertical CAE demo walkthrough](../../docs/demo-vertical-cae-workflow.md) — line-by-line test breakdown, agent prompt, inspecting the produced `.aieng` package.
- [AIENG agent workflow pattern](../../docs/aieng-agent-workflow.md) — reusable pattern for evidence → action → write-back loops.
- [Runtime architecture](runtime_architecture.md) — orchestration layer, tool adapters, FreeCAD bridge.
- [MCP setup](../backend/MCP_SETUP.md) — active workbench MCP server and configuration.
- [Legacy MCP runtime tools](../../legacy/aieng-freecad-mcp/docs/mcp_runtime_tools.md) — historical adapter tool contracts and limitations.
- [Repo boundaries](../../docs/repo_boundaries.md) — ownership, designed coupling points, what must not cross.
- [Mesh integration test](../backend/tests/INTEGRATION_MESH.md) — how to run real FreeCAD/Gmsh mesh generation, inspect ZIP artifacts.
