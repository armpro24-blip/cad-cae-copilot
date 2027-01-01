# aieng Workbench — Agent Guide

Canonical detailed guide for any AI agent (Claude Code, GitHub Copilot, OpenAI
Codex, Cursor, Cline, …) working in this workspace. This is the single source of
truth for detailed guidance — `CLAUDE.md` and `.github/copilot-instructions.md`
point here. The MCP tool `aieng.agent_readme` returns a compact operational
quickstart by default; `aieng.guide {topic}` extracts detailed sections from this
file, and `aieng.agent_readme {detail: "full"}` returns the complete document in
parts that fit an MCP client's output budget (`part`, `parts_total`, `next_call`).

---

## STOP — read this first

**Do NOT browse `aieng/src/` to understand what this system can do.**
That is the core semantic/package library, not the active CAD runtime. Its
`FakeBackend` stub produces no real geometry.

**The workbench is driven primarily through the `aieng-workbench` MCP server tools.**
If you see `aieng.*` / `cad.*` / `cae.*` tools in your tool list, use them — they
provide live UI events, topology feedback, and incremental modeling.

**If you do NOT have these MCP tools** (e.g. Kimi Code CLI without MCP
configuration), you are in **fallback mode**. You can still produce geometry by:
1. Writing build123d scripts and running them through the provided runner script.
2. Importing the resulting STEP file into the workbench with the provided importer
   script so it appears in the UI.
See the **Fallback mode** section below for the exact commands.

If the `aieng-workbench` MCP server is not in your tool list, it is configured in
this repo (`.mcp.json` for Claude Code, `.vscode/mcp.json` for VS Code/Copilot,
see MCP_SETUP for Codex, and see **Kimi Code CLI** notes in the Fallback section).

---

## First three calls every session

```
1. aieng.agent_readme                   → compact operational quickstart
2. aieng.list_projects                  → discover available project IDs
3. aieng.agent_context { project_id }   → geometry state, pointers, next steps
```

Call these **before** reading files or running code. `aieng.agent_context` gives
you the current geometry state, stale-artifact warnings, and the pointer IDs you
need to construct valid tool calls. Call `aieng.guide {topic}` only when the
current task needs detailed guidance; use `aieng.agent_readme {detail: "full"}`
only when the complete canonical guide is genuinely required.

The MCP server enforces task-guide reads per server session: CAD tools require
the `cad` topic, CAE/post-processing/topology-optimization tools require `cae`,
and package-lifecycle tools require `package`. A skipped read returns
`code: "guide_required"` without executing or requesting approval. The `cad`
and `cae` topics are the short contracts below (**CAD contract**, **CAE
contract**); `cad-reference` and `cae-reference` hold the longer rationale.
`aieng.agent_readme` returns the quickstart followed by both contracts, so
reading it unlocks `cad` and `cae` — one onboarding call. Reading part 1 of
`aieng.guide {topic: "full"}` or `aieng.agent_readme {detail: "full"}` — which
contains both contracts — unlocks all categories. Operators may explicitly disable this guard with
`AIENG_MCP_REQUIRE_GUIDES=0`.

**The server answers during long calls.** Tool bodies run in worker threads, so
a read-only call (`aieng.list_projects`, `aieng.agent_context`, …) is answered
while a CAD build or a solver run is still going — measured, a liveness ping
sent 2 s into a 16 s build returns in 0.01 s. Two guarantees come with that:
mutations targeting the **same project** are serialized, so concurrent writes
cannot interleave inside one `.aieng` package; and at most
`AIENG_MCP_MAX_CONCURRENT_TOOLS` (default 8) tool bodies run at once. Do not
read a slow tool as a dead server, and do not fire the same mutation twice
because the first has not returned — it is running.

**A tool is a writer unless it is registered `read_only=True`.** That one flag
decides the per-project lock, the `readOnlyHint` clients use to run calls in
parallel, and whether inspection-only mode blocks the tool. It used to default
to `not requires_approval`, which labelled 24 package writers read-only
(`cae.setup_static`, `cae.generate_mesh`, `opt.writeback_to_shape_ir`, …); in a
2026-11-05 headless trial every agent run sent two writes to one project in a
single message, and one run's mesher read a half-written package
(`BadZipFile`). When you add a tool that writes nothing, say so; otherwise leave
the default.

---

## CAD contract

What `aieng.guide {topic: "cad"}` serves: the rules for `cad.*` tools. Reasons
are in `cad-reference`, helpers in `cad-helpers`, design/engineering modes in
`cad-modes`.
Refusals return a `code` and a message that say what to do next — follow them.

**Approval.** Before a new request's first CAD mutation, show a
modeling plan (parts, key dimensions, assumptions) through your native question
tool (Claude Code `AskUserQuestion`, Codex `request_user_input`) with Approve /
Revise / Cancel; without one, call `cad.confirm_modeling_plan`. A printed "please
confirm" is not a confirmation. After approval, iterate within it; ask
again only if the goal or scope changes.
If several like features fit and none is selected, ask which.
`cad.restore_snapshot`, `aieng.apply_shape_ir_patch`, `aieng.delete_project` and
`cae.run_solver` are approved individually.

**Code contract for `cad.execute_build123d`.**
- Bind the final model to a variable named **`result`**. No export calls.
- Give every part a `.label` (canonical names for mechanical parts: `base_plate`,
  `rib`, `boss`, `flange`, `wall`, `cover`, `mounting_hole_pattern`, …) and a
  `.color = Color(r, g, b)`; combine parts with `Compound(children=[...])`.
- Declare every dimension a user may change as an **UPPER_SNAKE_CASE** constant.
  Literals cannot be edited by `cad.edit_parameter` or swept by `opt.*`.
- Encode intent that must hold with `require(condition, "message")`; a violation
  fails the build as `code: "design_rule_violation"`.
- `mode: "replace"` (default) is the whole model. `mode: "append"` runs the stored
  script first and exposes it as `previous_result`; use it only when
  `cad.get_source` reports `has_base: true`, and still reassign `result`.
- Pass `model_kind: "organic"` for characters, vehicles and products.
- Helpers (`housing`, `rib`, `boss`, `rounded_box`, …) and standard parts
  (`fastener`, `bearing`, `gear`, …) need no import; see `cad-helpers`. Impossible
  inputs raise `ValueError`; substitutions are reported in `helper_adjustments`.

**Read every build response before the next step.**
- Look at all four views of the thumbnail and compare
  against the reference image when one is attached (`cad.set_reference_image`,
  `cad.search_reference_image`).
- `geometry_report_summary`: non-zero `floating` or `symmetry_issues` → call
  `cad.design_review` and fix before reporting done.
- `modeling_fidelity.level` `crude` or `basic` → not done; improve the form.
- `editable_parameters.total == 0` → re-emit with named constants before done.
- `helper_adjustments` → a helper built something other than what was asked.

**Editing.**
- Pure dimension change: `cad.edit_parameter {featureId, parameterName,
  newValue}`. Your own part label and constant work (`featureId: "beam",
  parameterName: "THICKNESS"`) when unambiguous; otherwise
  `cad.list_editable_parameters` lists the ids. A parameter with
  `scope: "global"` moves several parts.
- Read `regression_diff.verdict`: `clean`; `collateral_change` (parts you did
  not target moved — named in `collateral_parts`); `identical`
  (wrong constant or a clamped value); `topology_changed` (a part appeared or
  disappeared).
- One part: `cad.replace_part {label, code}` / `cad.remove_part {label}`.
- User says how it is made ("we mill it"): pass `made_by` with the next edit.
- Undo: `cad.undo {expected_revision_id}` (`revision_id` in
  `aieng.agent_context`; `redo: true` reapplies). Older: `cad.restore_snapshot`.
- Geometry changes invalidate CAE results: re-analyse per the CAE contract.

**Before calling a part done:** `cad.design_review` for manufacturability, symmetry and
fixes, `cad.validate_targets` against a `cad.author_brief`, `cad.diagnose` for a
verdict. Mounted on another part: `fits_onto` (its project_id).

**"This"** is `selection` in `aieng.agent_context {}` while `selection_state` is
`current`; else ask. **STEP**: `cad.export_step`; other software: `aieng.export_handoff`; one
analysis file or native part: `aieng.convert_file`; two revisions: `aieng.compare_files`. **Drawing**:
`cad.generate_drawing`; pass on its `not_dimensioned`.

**Pointers.** Use `@face:`, `@feature:`, `@edge:`, `@group:`, `@artifact:` ids
only as tools return them.

---

## CAE contract

What `aieng.guide {topic: "cae"}` serves: the rules for `cae.*`, `opt.*` and
`postprocess.*` tools. The measured failures behind each rule are in
`cae-reference`; multi-part assemblies are `cae-assembly`. Refusals return a
`code` and a message (often `recommended_next_calls`) — follow them, never
work around them.

**An existing part (a STEP file): one call.** `cae.analyze_step {step_path,
material, fix, load, mesh_size_mm}` (approval) creates a project, imports the
STEP, binds the setup in the same words as `cae.setup_static`, meshes, solves
and returns the results, what it bound and the checks below. Its `imported`
block gives the part's size in mm, its bodies and the length unit the file
declared: check the size before trusting a number (an inch file read as mm is
25.4x off). A refusal after
the project exists comes back with the `project_id`;
call it again with that `project_id`. The
same STEP's import is reused only while it is still the meshed geometry and has
real OCC topology; otherwise the refusal says which
(`project_has_other_geometry`, `no_real_topology`) — follow it, usually by
omitting `project_id`.

**Analysing — set up once, then one call per analysis.**
1. `cae.setup_static {project_id, material, fix, load: {at, force_n, direction}}`
   — ordinary words: `bottom`/`top`/`left`/`right`/`front`/`back`, `±X/±Y/±Z`,
   `largest flat face`, `bolt holes`, `bore`, `outer cylinder`, any scoped to a part
   (`"rib_main top"`), `outermost top` / `largest top` when those two faces
   differ, or `@face:` ids. Read the echo (face, area, normal, part)
   to check it. Ambiguous words return
   `needs_user_input` with `candidates`: choose, never guess. A `load` list
   acts together; another load case is another setup and run. Other loads:
   `{at, torque_n_m, direction}` (the axis), `{at, pressure_mpa}`,
   `{at, force_n, direction, point_mm}` (acts off the part; `type: "point_force"`: on it),
   `{type: "bearing", at, force_n, direction}`, `{type: "gravity"}`
   (`acceleration_g`, `direction`). `fix` words are fully fixed; else
   `{at, type}`: `sliding`, `symmetry`, `hinge`, `{at, axes: "xz"}`
   (free along y). `thermal`: fix `{at, temperature_c}` and/or load `{at, power_w}`,
   `{film_w_m2k, ambient_c}` (air cooling, every free face without `at`). Mixed materials: `set_part_material` first. To record a load case with acceptance criteria use
   `cae.author_load_case`, then `cae.apply_load_case`.
2. `cae.run_simulation_pipeline {project_id, mesh_size_mm}` (approval) meshes
   (quadratic C3D10; with no size given, about 60,000 elements and never below
   2.5 mm; `mesh.size_basis` says why), writes the deck, solves into the next
   free `run_NNN` and returns `metrics`, `mesh.accuracy_band`, `acceptance_verdict` (when criteria
   are recorded) and `change_since_previous_run`.
3. After any geometry change (`cad.edit_parameter`, a rebuild, a part edit),
   call it again — `{project_id}` is enough. It re-meshes at the previous size
   solves a new run, and its
   `change_since_previous_run` is the before/after. Faces that moved are
   re-found from the words recorded by `cae.setup_static`, or — for an explicit
   `@face:` — from the face's type, normal and area when exactly one face still
   matches; each move is reported as a warning. If neither picks one face the
   deck is refused (`unbound_setup_faces`): re-run `cae.setup_static` with words
   or the new `@face:` ids.
4. `report.generate` writes an HTML report (or `format: "pdf"`).

**Step by step, when you need the control:** `cae.generate_mesh` →
`cae.prepare_solver_run` (preflight, follow `recommended_next_calls`) →
`cae.generate_solver_input {run_id}` → `cae.run_solver {input_deck_path}`
(approval) → `cae.extract_solver_results` → `cae.compare_runs`. Each re-solve
needs a **new** `run_id` (`run_002`, …); out-of-order use is refused: an old mesh
as `stale_mesh`, a pre-edit deck as `stale_deck`, a `run_id` that disagrees
with the deck path as `run_id_conflict`. `cae.compare_runs` re-reads each run's
own result; `geometry_changed: false` means both runs solved the same geometry.
Stresses are compared peak to peak: check `peak_location` from
`cae.extract_field_regions` before saying a change happened "at" a place.

**Analysis types** (`analysis_type` in `cae.setup_static`): `static`,
`modal`, `buckling`, `thermal`, `thermal_structural` (optional `thermal_cycle`).
No fatigue or durability, nonlinear contact, bolt preload, or loads
and restraints on edges or points. Say so instead of substituting another
analysis — a yield-based sizing sweep is not a fatigue answer.

**Before you quote a number.**
- Never claim a solver result unless `cae.run_solver` completed and the
  extraction returned values.
- Report the `credibility` tier and its `qualifications` with the number:
  `executed_solver_result` > `proxy_assembly_result` > `surrogate_prediction` >
  `critique_finding`; `unverified`, `unreliable_mesh` and `stale_geometry` mean
  the number must not be presented as a result.
- Mesh `accuracy.band`: `unreliable` → the stress is likely under-predicted, so
  refine and re-solve. `band: null` (not judged, e.g. hollow parts) → say so and
  run `cae.mesh_convergence` (approval) before relying on it. The band is a
  heuristic; only a converged `cae.mesh_convergence` establishes mesh
  independence.
- `max_von_mises_stress` is the peak of nodal-averaged stress; a sharp
  concentration is higher. Read `stress_peak` (pipeline) or each cluster's
  `peak_singularity` (`cae.extract_field_regions`): `singular: true` means the
  peak sits within one element of a sharp concave edge (no finite stress in
  linear elasticity; refinement raises it without limit) or of a fully fixed
  face, where it MAY be singular or finite — a reason to withhold it and
  investigate, not proof. The fixed-face distance is to the face's bounding box
  (`distance_basis: "face_bounding_box"`), which for an inclined or curved face
  can be far below the true distance. Everything is judged from the producing
  run's `deck_provenance.json` (restraint DOFs, face bindings, element size);
  what that run did not record, or a geometry it was not solved on, is
  reported as not examined —
  quote the displacement or a stress away from it, never that peak.
  `singular: false` is not convergence. `max_temperature` is in the units of
  the applied temperatures.
- `cae.extract_field_regions` always returns clusters: check
  `field_statistics.near_uniform` before calling one a hot spot.

**Optimization and studies** (`opt.*`, `cae.mesh_convergence`; solving ones
need approval). `opt.sizing_sweep` / `opt.doe_sizing_study` vary named
constants only, never recommend a variant solved on an `unreliable` mesh, and
apply a winner only with `apply_winner=true`. Topology derivation may return
`needs_user_input`; resolve it (e.g. `design_space_node: "whole_model"`,
`dimension: "3d"`) — do not pass the refusal on as a problem.

**Solver missing.** If `cae.prepare_solver_run` reports no CalculiX, tell the
user; installation is in `cae-reference`. Do not install it yourself.

---

## Workflow priority matrix

Use this to pick the correct path when multiple options exist.

| Situation | Preferred path | Skill / contract | Fallback |
|-----------|---------------|------------------|----------|
| Create or extend CAD geometry (new model, additive features, substantial edits) | MCP-first `cad.execute_build123d` | `aieng-cad-authoring` | Write build123d script locally, import STEP |
| Pure dimensional tweak on existing editable model | `cad.edit_parameter` | `aieng-cad-authoring` | — |
| Engineering audit / read-only critique | `cad.critique` | `aieng-cad-authoring` | — |
| CAE readiness → solver → results | MCP-first `cae.*` pipeline | `aieng-cad-cae-copilot` | — |
| Schema/tool implementation or legacy IR plan editing | `aieng/` core library CLI | (no skill) | — |
| No MCP tools available (Kimi CLI, plain terminal) | Local script runner + STEP importer | — | See **Fallback mode** below |

Rules:
1. **MCP workbench first.** If `aieng.*` / `cad.*` / `cae.*` tools are in your tool list, use them. They provide live UI events, topology feedback, and incremental modeling.
2. **Fallback only when MCP is unavailable.** Do not bypass the MCP tools just because a local script is faster to write.
3. **Pick the right skill.** `aieng-cad-authoring` is for CAD mutation and read-only inspection. `aieng-cad-cae-copilot` is for evidence-first CAE workflows (setup, solver, results). Do not mix the two.
4. **Never claim a solver ran unless `cae.run_solver` completed and result artifacts exist.** See the `aieng-cad-cae-copilot` hard rules.

---

## Workspace layout

`cad-cae-copilot` is the single source checkout. The paths below are directories
within it, not separate repositories to clone, fork, or synchronize.

| Path | Status | Purpose |
|------|--------|---------|
| `aieng-ui/backend/` | **Active** | FastAPI backend + MCP server + all tools |
| `aieng-ui/frontend/` | **Active** | React workbench UI |
| `aieng/` | Core library | Semantic package format library — `.aieng` package engine, Shape IR, schemas, validation, CLI, artifact/evidence model |
| `aieng-agent-skills/` | Active | Agent skill definitions |

### Development path rules

- When developing the workbench, follow the [risk-based testing workflow](CONTRIBUTING.md).

- **CAD/CAE execution work** starts from `aieng-ui/backend`. That is where
  build123d/OCP runs, MCP tools are registered, and the active runtime lives.
- **Shape IR, schema, validation, `.aieng` package/evidence model** work starts
  from `aieng/`. This is the core semantic library; it is **not** legacy.

---

## Frontend maintainability rules

When editing `aieng-ui/frontend/`, think about maintainability before adding or
changing code:

- Keep `src/App.tsx` as a lightweight composition layer. Do not put workflow
  orchestration, data fetching, domain actions, or large JSX trees directly in
  `App.tsx`.
- Prefer focused hooks and modules by responsibility: runtime settings, agent
  runs, geometry pointers, CAD/CAE actions, live activity streams, and pure
  formatting/helpers should live in separate files.
- Do not replace one giant file with another. If a module grows beyond a single
  clear responsibility, split it before adding more behavior.
- Preserve existing UI behavior and styling during refactors. Move code first,
  verify, then simplify.
- Remove dead components, helpers, constants, and types once they are no longer
  reachable from the active UI or API surface. Do not keep obsolete panels around
  "just in case" unless there is a concrete owner and integration path.
- For new UI work, prefer reusable components and explicit prop contracts over
  hidden cross-file coupling. Use TypeScript build results and reference searches
  to prove that cleanup is safe.

### Page or chat: decide before adding a control

The user talks to an agent and looks at this page. Give each its own job:

- **The page** is for what a person must see, point at or approve: the 3D model, results,
  comparisons, the selection, approvals, undo and downloads.
- **The chat** is for everything one sentence can say. The agent offers it at the end of its
  answer, once, when it is useful. The wording lives in the server instructions
  (`_SERVER_DESCRIPTION` in `aieng-ui/backend/app/mcp_server.py`, kept under 2,000
  characters because some clients cut longer text).

Before adding a button, panel, tab or page, answer two questions:

1. Does the user look at, point at or approve something there? If not, do not add it.
2. Does it only write a sentence for the agent, or ask for something the agent knows or can ask
   in the chat? Then it belongs in the chat.

So a new tool, file format or option needs an MCP tool and a clear answer, and usually no new
control. A new download joins the **Export** menu. If a page is the only way to do something,
say why in the pull request.

Measured on this page (2026-12): a file-conversion page, a materials and parts library, and
"Fix" / "Finer mesh" / "Apply winner" buttons had all been built although they only restated
what the agent could offer in one sentence. Their entries were removed.

### Agent run display state

> **Post-cutover note (#17, #8).** The in-UI chat and its run→transcript
> rendering were removed in the MCP-first cutover, so the former display-state
> contract here (terminal-run transcript tones, `planToTranscriptItem` /
> `normalizeTerminalPlanSteps`, the per-row transcript items) no longer applies —
> those projection helpers and `chatTranscript.ts`'s `Transcript*` types were
> deleted. What survives is `isTerminalAutopilotStatus` (in
> [`chatTranscript.ts`](aieng-ui/frontend/src/app/chatTranscript.ts)), used by the
> activity-stream fallback to tell terminal (`completed` / `failed` / `cancelled`)
> runs apart from active ones. If an in-UI run transcript ever returns, restore a
> display-state contract along with it.

### Composer slash commands and routing — REMOVED

**Do not go looking for `engine.py`, `intent_resolution.py`, `INTENT_REGISTRY`,
or `simulation_workflow.py` — they no longer exist.** The in-app chat composer
and the whole backend intent-routing layer (slash commands `/build` `/modify`
`/critique` `/explain` `/simulate`, natural-language intent resolution,
mutation guards, parametric-edit slot bias, follow-up normalization, and
`@`-mention routing) were deleted in the MCP-first cutover (#17, #8).

Prompt-driving now happens entirely in the **connected agent** (Claude Code,
Codex, Cursor, …) over MCP. The agent reads intent from the user's own sentence
and selects tools directly; the workbench enforces its boundaries at the tool
layer — the modeling-plan confirmation and the approval gates on
`cae.run_solver` / `cad.restore_snapshot` / `aieng.delete_project` /
`aieng.apply_shape_ir_patch` — not through a command vocabulary. Users do not
need to learn slash commands; see [`docs/prompt-guide.md`](docs/prompt-guide.md)
for the sentences that work.

Surviving pieces, still used and still accurate:
- `agent_autopilot/parameter_binding.py` — `build_parameter_index` /
  `summarize_parameter_index`, the single source behind
  `cad.list_editable_parameters`, the `editable_parameters` field on build/edit
  responses, and the Editable Parameters panel below.
- `agent_autopilot/mention_binding.py` and `agent_autopilot/simulation_readiness.py`
  — pure helpers; the honesty contract they implement (`known` true/false/null,
  never a fabricated target) still holds wherever they are called.
- `components/chat/composerIntent.ts` — the frontend parser survives, but no
  backend consumes its output; treat it as inert until something does.

**Workbench layout.** The model and its result fill the window. Left: parts,
faces, loads, supports and hot spots
([`ModelBrowser.tsx`](aieng-ui/frontend/src/components/workbench/ModelBrowser.tsx)).
Right: one inspector with Task / Compare / Checks tabs
([`Inspector.tsx`](aieng-ui/frontend/src/components/workbench/Inspector.tsx)).
Bottom: three separate verdicts — did it solve, can it be trusted, does it pass
([`verdicts.ts`](aieng-ui/frontend/src/app/verdicts.ts)). They only word
`result_contract` and `design_target_comparisons`; never derive one from another.
The one exception: after a model change (`claim_tier: "stale_geometry"`) the third
reads "Solve again to know", because its comparison describes the earlier shape.
- **Task.** One selection model covers the tree and the 3D view. The tab turns
  selection + goal + allowed scope into text for the connected agent
  ([`agentTask.ts`](aieng-ui/frontend/src/app/agentTask.ts)). The workbench cannot
  start an agent or cancel a running tool, and says so. **Activity** lists tool
  calls from the activity stream plus the stored runtime runs
  ([`runFeed.ts`](aieng-ui/frontend/src/app/runFeed.ts)). A runtime run is
  `completed` once its tool returned, even when the tool returned an error, so
  `runOutcome` reads the tool's own status.
- **Compare.** Two runs via `cae.compare_runs`, with size, volume and mass read
  from the CAD snapshot that recorded the same geometry revision
  ([`runGeometry.ts`](aieng-ui/frontend/src/app/runGeometry.ts)). No matching
  snapshot reads "not recorded"; a neighbouring one is never substituted. It opens
  on the latest run against the last one that solved another geometry revision.
- **Convert page** (`#convert`, [`ConvertPage.tsx`](aieng-ui/frontend/src/components/ConvertPage.tsx)).
  One file in, one ZIP out, without a project or an agent. No button leads here: the connected
  agent offers the file in the chat when a part or analysis is finished, and the page opens for a
  dropped file that the workbench cannot show. `POST /api/conversions` runs
  `aieng.convert_file` on the upload and keeps the result for a day. The page only words that
  tool's answer. A file dropped anywhere goes through
  [`useFileIntake.ts`](aieng-ui/frontend/src/app/useFileIntake.ts): models open as a project,
  native CAD parts and a ZIP with a CATIA V5 assembly by way of STEP, and everything else opens this page.
- **Compare page** (`#compare`, [`ComparePage.tsx`](aieng-ui/frontend/src/components/ComparePage.tsx)).
  Two STEP or native CAD files in, a list of measured changes and a coloured 3D view out, without
  a project. An agent answers the question in the chat with `aieng.compare_files` and opens
  this page only to show the colours (`aieng.open_workbench {comparison}`, `#compare=ID`, kept for a
  day). Page and tool share [`file_compare.py`](aieng-ui/backend/app/file_compare.py), which words
  the changes and runs [`step_diff.py`](aieng-ui/backend/app/step_diff.py) in its own process. It compares surface by
  surface and subtracts no solids. "No difference" is said only when no changed surface was found
  and the volumes agree. Two CAD parts dropped together on the workbench open this page.
- **Imported STEP previews** hold one primitive per face (Y-up, metres), like build123d
  previews, so a click names its face. Projects imported before that have one merged
  trimesh mesh (Z-up, mm); `inGlbFrame` aligns it and picking goes by the hit point.

**Editable Parameter Explorer (discovery surface).** The "point" half of
point-and-shoot: the editable-parameter index (`build_parameter_index` +
`summarize_parameter_index` in
[`parameter_binding.py`](aieng-ui/backend/app/agent_autopilot/parameter_binding.py),
each entry now carrying a `scope` of `local` / `global` / `unscoped`) is exposed
read-only via the `cad.list_editable_parameters` tool so the user and agent can
see **what can be edited fast** before editing — and pick a precise
`cad.edit_parameter` target. Same single source the build/edit responses'
`editable_parameters` field reports;
`global` parameters are flagged as shared (edits ripple), `local` as the safe
single-part edit.
- **Frontend panel.** The workbench renders an **Editable Parameters** panel
  ([`EditableParametersPanel.tsx`](aieng-ui/frontend/src/components/EditableParametersPanel.tsx),
  fed by `useEditableParameters` → `GET /api/projects/{id}/editable-parameters`,
  shaped by the pure
  [`editableParameters.ts`](aieng-ui/frontend/src/app/editableParameters.ts)). It
  lists each part's dimensions under its name, then those shared by several parts.
  After typing a value, **Review** opens a proposal (`parametric-edit-proposals`)
  below the dimension with the change and its risks. The model changes only on
  **Apply**.
- **Sibling read-only panels (Checks and Compare tabs).** They show backend audits the agent
  already produces and have no action buttons: the agent proposes the next step in the chat.
  - **Critique panel** ([`CritiquePanel.tsx`](aieng-ui/frontend/src/components/CritiquePanel.tsx),
    `useProjectCritique` → `GET /api/projects/{id}/critique`, shaped by
    [`critiqueFindings.ts`](aieng-ui/frontend/src/app/critiqueFindings.ts)) — the
    deterministic `cad.critique` findings grouped by severity, each with its
    suggested fix.
  - **Sizing Sweep panel** ([`SizingSweepPanel.tsx`](aieng-ui/frontend/src/components/SizingSweepPanel.tsx),
    `useSizingSweepReport` → `GET /api/projects/{id}/sizing-sweep-report`,
    shaped by [`sizingSweepReport.ts`](aieng-ui/frontend/src/app/sizingSweepReport.ts)) —
    renders the latest `analysis/sizing_sweep_report.json` (written by
    `opt.sizing_sweep`) as a ranked variant table.
  - **Mesh Convergence panel** ([`MeshConvergencePanel.tsx`](aieng-ui/frontend/src/components/MeshConvergencePanel.tsx),
    `useMeshConvergenceReport` → `GET /api/projects/{id}/mesh-convergence-report`,
    shaped by [`meshConvergenceReport.ts`](aieng-ui/frontend/src/app/meshConvergenceReport.ts)) —
    renders the latest `analysis/mesh_convergence_report.json` (written by
    `cae.mesh_convergence`) with per-metric GCI / apparent-order / verdict.
- **Assembly-check viewer overlay (in-3D affordance).** The model viewer has a
  "Assembly problems" toggle ([`ModelViewer.tsx`](aieng-ui/frontend/src/components/ModelViewer.tsx),
  fed by `useGeometryReport` → `GET /api/projects/{id}/geometry-report`, shaped by
  [`geometryReport.ts`](aieng-ui/frontend/src/app/geometryReport.ts), drawn by
  [`assemblyCheck.ts`](aieng-ui/frontend/src/components/viewer/assemblyCheck.ts)).
  It draws a **red** wireframe box around each floating part and an **amber** box
  around each part in a broken / missing left-right symmetry pair — the same
  `geometry_report` structural signals `cad.design_review` folds in, made visible
  in 3D. Read-only; the toggle only appears when there is at least one alert.
- **Selectable result fields (#251).** The viewer field picker exposes the full
  CAE post-processor catalog: stress tensor components (Sxx…Syz), principal
  stresses (S1/S2/S3), Tresca / max shear, displacement magnitude and per-axis
  components (Ux/Uy/Uz), and safety factor (yield ÷ von Mises). The backend
  `/api/projects/{id}/fields/{name}` and `/cae-result-fields` endpoints serve all
  of them from the FRD when available, with honest synthetic fallbacks and units
  when no solver result is present.
- **Field peak/min markers + click-to-query probe (#252).** When a real FRD field
  overlay is active, the viewer draws a red sphere/label at the field maximum and
  a blue sphere/label at the minimum (`fieldMarkers.ts` +
  `useFieldMarkerOverlay.ts`). Clicking anywhere on the model opens a probe tooltip
  with the exact value, unit, nearest-node coordinates, and face pointer (if the
  hit primitive maps to a B-Rep face). The probe is implemented in
  `useFieldProbe.ts` and rendered by `ViewerOverlays.tsx`; it reuses the same
  nearest-node grid as the colormap so the readout matches what the user sees.
- **Field legend controls (in-legend colormap + range + bands + threshold) (#254).**
  The floating legend for the active solver result field
  ([`FieldLegend.tsx`](aieng-ui/frontend/src/components/FieldLegend.tsx)) is now
  interactive. Users can clamp the min/max range, pick from the built-in colormaps
  (`thermal`, `coolwarm`, `viridis`, `grayscale`), switch between continuous and
  discrete bands, and isolate regions above a threshold. The mapping is recomputed
  client-side in
  [`fieldColors.ts`](aieng-ui/frontend/src/components/viewer/fieldColors.ts)
  (`applyFieldColors`, `effectiveFieldRange`, `normalizeFieldValue`) and reapplied
  by `useFieldColorOverlay` without reloading the preview asset. Reset restores the
  solver-derived defaults. State lives in `useWorkbenchApp` and is reset when the
  project or selected field changes.
- **Load-case / analysis-step selector (#256).** When a CAE result summary reports
  multiple load cases, a `LoadCasePicker` appears next to the field picker in
  [`ViewerPane.tsx`](aieng-ui/frontend/src/components/ViewerPane.tsx). Switching
  the selector passes `load_case_id` to
  `GET /api/projects/{id}/fields/{field_name}`, which selects the matching FRD
  step on the backend. State lives in `useWorkbenchApp` and resets to the first
  available load case when the project changes.
- **Result animation / deformed-shape playback (#255).** The deformed-shape overlay
  (`DeformationControls` in
  [`DeformationControls.tsx`](aieng-ui/frontend/src/components/viewer/DeformationControls.tsx))
  adds a **Play / Pause** button and a choice between **Sweep** (scale 0→1→0) and
  **Oscillate** (scale ±1) modes. Animation updates deformed geometry positions via
  `applyDeformationScale` in a `requestAnimationFrame` loop rather than rebuilding
  the mesh every frame. This works for any displacement-sourced FRD field,
  including modal and buckling mode shapes.
- **CAE setup overlay (in-3D affordance, #247).** The model viewer has a "Loads and supports"
  toggle ([`ModelViewer.tsx`](aieng-ui/frontend/src/components/ModelViewer.tsx),
  fed by `useCaeSetupOverlay` → `GET /api/projects/{id}/cae-setup-overlay`, drawn by
  [`caeSetupOverlay.ts`](aieng-ui/frontend/src/components/viewer/caeSetupOverlay.ts)).
  It renders **load arrows** (scaled/labeled with magnitude N), **constraint glyphs**
  (fixed-support cones), and tinted bound-face highlights for loaded (red) and
  constrained (blue) faces from `simulation/setup.yaml` + `cae_mapping.json`.
  Stale/unresolved face refs are flagged with an amber marker instead of being
  silently dropped. Read-only; the toggle only appears when a CAE setup exists.
- **Field-region cluster markers (in-3D affordance, #249).** The model viewer has a
  "Hot spots" toggle ([`ModelViewer.tsx`](aieng-ui/frontend/src/components/ModelViewer.tsx),
  fed by `useFieldRegions` reading `analysis/field_regions.json`, drawn by
  [`fieldRegionMarkers.ts`](aieng-ui/frontend/src/components/viewer/fieldRegionMarkers.ts)).
  It places a 3D marker at each high-stress / high-displacement cluster,
  at its recorded `peak_location` or, in older packages, at the centroid without a value,
  colored by field type (stress = red, displacement = blue) and sized by relative
  magnitude. Clicking a marker frames the camera on the cluster and surfaces its
  metric value plus any associated `@face:` pointer. Read-only; the toggle only
  appears when `cae.extract_field_regions` has produced clusters.
- **FE mesh preview overlay (in-3D affordance, #250).** The model viewer has a "Show
  mesh" toggle ([`ModelViewer.tsx`](aieng-ui/frontend/src/components/ModelViewer.tsx),
  fed by `useMeshPreview` → `GET /api/projects/{id}/mesh-preview`, drawn by
  [`meshPreview.ts`](aieng-ui/frontend/src/components/viewer/meshPreview.ts)).
  When a `simulation/mesh.inp` exists, toggling overlays the FE mesh as a
  semi-transparent cyan wireframe (surface edges extracted from the solid
  elements) on top of the smooth geometry and shows a small stats chip with the
  element count and target mesh size. A coarse-mesh warning flag is shown when
  the element count is very low. Read-only; the toggle only appears when a mesh
  is present and degrades cleanly when `mesh.inp` is absent.

---

## What the workbench can actually do

### Real 3D CAD modeling (no API key needed)

`cad.execute_build123d` runs caller-supplied Python code against **build123d**
(the real OpenCASCADE geometry kernel) and produces actual STEP/STL/GLB files.
This is NOT a stub. Supported operations include:

- Primitives: `Box`, `Cylinder`, `Cone`, `Sphere`, `Torus`
- Operations: `extrude`, `revolve`, `loft`, `sweep`
- Modifications: `fillet`, `chamfer`, `shell`, `mirror`
- Boolean: add / `subtract` (`Mode.SUBTRACT`) / intersect
- Patterns: `PolarLocations`, `GridLocations`, `Locations`
- Holes, slots, countersinks

Enough to model most mechanical parts: housings, brackets, enclosures, manifolds,
and simplified consumer-product bodies.

**Code contract:**
- Bind the final model to a variable named **`result`**.
- Do **not** include export calls — the runner adds `export_step` / `export_stl` /
  `export_gltf` (build123d 0.10.0; exports are free functions).
  - If you absolutely must export manually (fallback mode), use `export_gltf(result, path, binary=True)`
    to produce a real binary GLB. Without `binary=True`, build123d writes a JSON
text file that the frontend cannot render.
- A `+` that yields a `ShapeList` is auto-wrapped in a `Compound`, so unions export fine.

**Assert design rules — `require(condition, message)`.** The runner injects a
`require()` helper (and treats a bare `assert` the same way) so you can embed
design constraints that **deterministically fail the build** instead of hoping
they hold. A failed `require()` returns a structured
`code: "design_rule_violation"` with your message (not a raw traceback); a
passing one is a no-op. Use it to encode intent that must stay true across edits
— "verified by construction":
```python
WALL_THICKNESS = 3.0
require(WALL_THICKNESS >= 3.0, "wall below 3mm CNC minimum")
require(len(result.children) == 4, "expected exactly 4 motor pods")
```
This composes with the deterministic `critique_diff` returned by every edit (a
guard against *introducing* violations) — `require()` is the guard you author
up front against ever building them in the first place.

**Name your parts.** Set `.label` on shapes and combine them with a `Compound` so
each part gets a semantic ID you can reference later (instead of anonymous
`body_001`). Labels appear as named parts in `topology_map.json` and as
`named_part` features in `feature_graph.json`.

**Color your parts.** Set `.color = Color(r, g, b)` (RGB in 0..1) on each part.
Colors flow through to **both** the agent thumbnail (so you can visually tell
parts apart) **and** the GLB the UI viewer displays. Parts without a `.color`
get a cycling palette in the thumbnail; in the UI they appear default-grey.
Use color to make part boundaries readable and to encode design intent
(e.g. red structural, blue moving, silver mechanical).
```python
from build123d import *
body = Box(40, 40, 10); body.label = "fuselage"
body.color = Color(0.78, 0.15, 0.15)   # red
fl = Cylinder(3, 30); fl.label = "motor_pod_FL"
fl.color = Color(0.20, 0.30, 0.65)     # blue
result = Compound(children=[body, fl])
```

**Incremental modeling (`mode: "append"`).** Instead of resubmitting the whole
script each step, append onto the previous result:
- `mode: "replace"` (default) — the script is the whole model.
- `mode: "append"` — the previously-stored script runs first; its model is exposed
  as **`previous_result`**. Your code adds to it and must still reassign **`result`**.
  Requires an existing model (run once with `replace` first). Labels from earlier
  steps are preserved.
```python
# step 2, mode=append — keeps the fuselage + motor_pod_FL from step 1
from build123d import *
arm = Cylinder(3, 30); arm.label = "motor_pod_FR"
result = Compound(children=[previous_result, arm])
```

**Visual feedback (multi-view contact sheet).** `cad.execute_build123d` returns a
single PNG with **four labelled views in a 2×2 grid: front, side, top, iso**.
If a reference image is attached to the project (see "Reference image
calibration" below) the layout becomes 2×3 with the reference filling the
rightmost column for side-by-side comparison. The image arrives as an MCP
image content block (disable with `{"thumbnail": false}`).
**Look at all four views** — each catches problems the others hide:
- **front** — wrong proportions (e.g. arms reaching to feet), left/right symmetry
- **side** — overhangs, depth, parts sticking out forward/back
- **top** — layout in the XY plane, parts hidden behind others in front view
- **iso** — overall 3D form

Don't judge from face counts or bounding boxes — actually look at the views.

**Iterate using fail-first review.** Before adding more parts, list 3–5 reasons
the current build does **not** look like the target object (specific to view +
specific part), then list what's right. Decide the next iteration from the
failures, not from a preset plan. This works much better than building straight
through to the finish.

**Reference image calibration.** When the user names a real product, character,
or vehicle, attach a reference image once with `cad.set_reference_image`
(pass **exactly one** of `image_url` — `http://` or `https://` only, and it must
resolve to a public address — or `image_path` for a local file; giving both is
refused rather than resolved by precedence). Either source is capped at 25 MB
and 80 megapixels. The
reference is stored in the project's `.aieng` package and every subsequent
`cad.execute_build123d` thumbnail tiles it next to the 4 views, so you compare
proportions against the real reference instead of relying on memory.
Set the reference **before** starting iteration if you have one — that way
even the first build is calibrated. Without a reference you're guessing
proportions; with one, fail-first review can cite specific mismatches like
"forearm tapers wrong: reference shows widening toward the wrist, my build
narrows."

When the user names a real target but supplies **no** picture, call
`cad.search_reference_image { project_id, query }` (e.g. `query: "Boeing 747
side view"`). It searches Wikimedia Commons, attaches the best raster match via
the same path as `cad.set_reference_image`, and returns the matched `page_url`
so the source and its license can be verified. It degrades gracefully —
`status: "no_results"` just means proceed without a reference. (Agents with
their own image search can also find a URL and pass it to
`cad.set_reference_image` directly.)

**Response summary fields** (text-side feedback, useful when your client drops the image):
`named_parts` (all named parts now in the model), `parts_added` (what this step added),
`mode` (`replace`/`append`), `used_base` (whether an append consumed a prior model),
`geometry_report_summary` (always present in **both** `response_detail` modes — a one-line
`part_count / size / proportions / floating=N / symmetry_issues=N`; non-zero `floating` or
`symmetry_issues` is your cue to call `cad.design_review` and self-correct before reporting done),
and `modeling_fidelity` ({`level`: designed/basic/crude, `score` 0-100, `findings`}) — the
build's quality self-check; a `crude`/`basic` level means it reads as a primitive stack
(no edge-breaking, bare boxes) — don't report it done, improve it (e.g. via the `housing()` /
`rounded_box()` / `boss()` / `rib()` scaffolds) and re-build.

**`editable_parameters` — did you keep the model editable?** Every
`cad.execute_build123d` / `cad.edit_parameter` / `cad.replace_part` /
`cad.remove_part` response carries
`editable_parameters` ({`total`, `by_scope`, and a `hint` when total is 0}).
A model whose dimensions are **literals** has zero editable parameters, which
silently dead-ends the two things a user asks for next:
- the fast resize (`cad.edit_parameter`), and
- sizing optimization (`opt.sizing_sweep` / `opt.doe_sizing_study`) —
  both address a **named constant**, not a number in an expression.

`total: 0` is your cue to re-emit the same geometry with UPPER_SNAKE_CASE
constants **before** reporting done — not after the user asks "make it 8mm".
Declaring constants costs nothing and keeps the whole edit→verify→optimize loop
open:
```python
BEAM_LENGTH = 100.0      # editable + sweepable
BEAM_THICKNESS = 10.0
beam = Box(BEAM_LENGTH, 20.0, BEAM_THICKNESS)   # 20.0 stays frozen
```

**Quantitative geometry report (`geometry_report`).** Every `cad.execute_build123d`
and `cad.edit_parameter` response carries a deterministic `geometry_report` —
judge proportions from these *numbers*, not only the blurry thumbnail (LLMs read
ratios far more reliably than low-res 3D renders):
- `overall_proportions` — normalized H:W:D of the whole model (largest dim = 1.0).
- `parts[].ratio_to_largest` — each named part's size relative to the biggest part.
- `symmetry[]` — for left/right name pairs (`arm_L`/`arm_R`, `motor_pod_FL`/`FR`):
  `ok:false` = the pair is NOT symmetric (fix the coordinates); `align_residual_mm`
  is how far off the mirror is; `status:missing_partner` = you named one side only;
  `status:coincident` = both sides sit in the same place (the side coordinate was
  never negated). Size and coincidence are judged at 2% of the pair's own size,
  alignment at 2% of the model size — no absolute floor beyond the 1e-4 mm
  rounding of the stored bounding boxes.
- `gaps[]` — `status:floating` flags a part further from every other part than
  the mean part size (usually a coordinate typo); `near` = detached but closer
  than that (any visible gap — a joint you meant to close is still open);
  `touching` = bounding boxes meet; `floating_parts` lists the floating ones.
  All thresholds are relative, so the verdict does not depend on unit scale.
Cite specific numbers when iterating ("arm ratio_to_largest=0.5, too short → 0.7")
— this converts proportion judgment from eyeballing into a convergence metric.

**Parametric editing (`cad.edit_parameter`) — change one dimension fast, no LLM.**
When you want to resize an existing feature, do NOT regenerate the whole model.
`cad.edit_parameter` does a deterministic text replacement of a named constant in
`geometry/source.py` and re-executes build123d — sub-second to a few seconds,
fully reproducible. For this to work the source must declare dimensions as
**UPPER_SNAKE_CASE constants** (the system prompt enforces this on generated
code; do the same in hand-written code):
```python
MOTOR_POD_RADIUS = 3        # editable → feature_graph exposes radius_mm
fl = Cylinder(MOTOR_POD_RADIUS, 30); fl.label = "motor_pod_FL"
```
The feature graph then carries editable `parameters` with a `cad_parameter_name`
pointing back at the constant. Call it as:
```
cad.edit_parameter { project_id, featureId, parameterName, newValue }   [APPROVAL]
```
- `featureId` / `parameterName` come from the feature's `parameters` block in
  `feature_graph.json` (or `aieng.agent_context`).
- Validated against the parameter's declared `min_value`/`max_value` first.
- If the new value breaks the build, the package is left untouched and the error
  is returned — the prior geometry is preserved.
- Constants whose prefix is `GLOBAL_`/`DEFAULT_`/`WALL_`/`FILLET_`/`CHAMFER_` are
  also surfaced under a synthetic `Global Parameters` feature for shared dims
  (with exactly one named part, on that part: there is nothing to share them with).
  Any declared constant that matches no part name lands in a `Model Parameters`
  feature (or, if there's exactly one named part, on that part) — so every
  declared constant is editable.
Use `cad.execute_build123d` (mode=append/replace) only for changes that add or
remove geometry; use `cad.edit_parameter` for pure dimensional tweaks.

**`scope` is verified against the live source, not just the stored graph.** The
feature graph is an artifact written once by whatever binder existed at the time,
and it is served as current forever after — so a project built before a binder
improvement keeps the old attachment. Measured on a bracket built before the
constant→part fix: `PLATE_THICKNESS` dimensions the plate *and* positions the
rib, yet the stored graph filed it under `rib_main` as a `named_part`, i.e.
`scope: "local"` — "the safe single-part edit". The scope-risk gate reads the
same graph, so editing "the rib's thickness" asked for no `confirmScopeRisk`
confirmation and resized the plate. `regression_diff` still reported
`collateral_change`, but the flag exists to warn **before**.

Constant→part binding is pure text analysis, so both the listing and the gate
now recompute it from `geometry/source.py` at read time. The rule only ever
**widens**: a stored `global`/`unscoped` is untouched, and a stored `local`
whose constant touches several named parts becomes `global` with a `scope_note`
naming why. A constant used to build parts whose label is computed (`f"pin_{i}"`
in a loop) also counts as shared. Genuinely single-part parameters are unaffected — and the check is
self-healing, so a future binder improvement reaches old projects without
rebuilding them.

**Regression diff on every edit (`regression_diff`).** The `cad.edit_parameter`
response includes a `regression_diff` that compares the before/after topology by
named part — your safety net against an edit silently warping geometry it
shouldn't have. Read its `verdict` before trusting the result:
- `clean` — only the intended part(s) changed; `changed[]` lists each with
  `size_delta_mm` / `center_shift_mm`.
- `collateral_change` — **WARNING**: parts you did NOT target also moved
  (`collateral_parts` names them). Usually means the constant is shared across
  parts; reconsider the edit or split the constant.
- `identical` — nothing changed (wrong constant, or a no-op value).
- `topology_changed` — the part set changed (a part appeared/disappeared);
  unexpected for a pure dimensional edit.
(For edits to a `Global Parameters` constant, collateral is not judged — shared
dims are *meant* to move many parts.)

**Joined parts (`parts_joined`).** `previous_result + extrude(...)` on touching
parts makes one solid of them. The build response then names the parts under
`parts_joined`, and loads and supports set on them stay, with one warning per
binding at deck generation. This needs over half of the old part's material
inside the new solid, so a removed part still refuses, and so does joining parts
of different materials. To change one part only, use `cad.replace_part`.

The `regression_diff` verdict (`clean` / `collateral_change` / `topology_changed`
/ `identical`, with changed and collateral parts named) is returned in the
`cad.edit_parameter` tool response for the driving agent to read. The former in-UI
"verification line" rendering of it (`editVerification.ts` →
`runToTranscriptItems` → `EditVerificationLine.tsx`) was removed in the MCP-first
cutover (#17, #8) along with the chat transcript; the verdict itself is unchanged
in the tool output.

**Part-level edits — `cad.replace_part` / `cad.remove_part` (the visible loop).**
`append` only ADDS geometry; when you need to fix or drop ONE part of a
character/product without resubmitting the whole script, use these:
- `cad.remove_part { project_id, label }` — drops the part with that `.label`.
- `cad.replace_part { project_id, label, code }` — swaps it for new build123d
  `code` (which must reassign `result` to the new part and set `result.label`,
  normally back to the same name). The high-level helpers are available in `code`.
Both append a transform step to `source.py` (so the stored script stays
self-consistent) and re-execute — no LLM — and return a `regression_diff` so you
can confirm only the targeted part changed. **Build incrementally with these +
`append` so each step shows in the viewer** — that is how the user watches the
model assemble, instead of one monolithic build appearing at the end.

**Organic vs mechanical (`model_kind`).** `cad.execute_build123d` accepts
`model_kind`: `"mechanical"` runs the bolt-pattern + base-plate feature
heuristics, `"organic"` skips them, `"auto"` (default) infers from part labels
and helper usage. Pass `"organic"` for characters/vehicles/products — otherwise
the heuristics mislabel limb cylinders as `mounting_hole_pattern` and the bottom
face as a `base_plate`, cluttering the feature graph. The chosen kind is echoed
back in `feature_graph.model_kind`.

**Advanced-feature awareness in the feature graph.** Beyond named parts, the
feature graph now tags the modelling operations it detects in the source:
`loft`, `revolve`, `sweep`, `fillet` (with average radius), and `mirror`. This
lets you (and downstream tools) see whether a body was built with industrial-
design curves or plain primitive stacking.

Example — a simplified coffee-machine body:
```python
from build123d import *
with BuildPart() as bp:
    Cylinder(radius=55, height=200)
    fillet(bp.edges().filter_by(Axis.Z, reverse=True), radius=8)
    with Locations((0, 0, 80)):
        Cylinder(radius=40, height=100, mode=Mode.SUBTRACT)
    with Locations((63, 0, 30)):
        Cylinder(radius=8, height=25, rotation=(0, 90, 0))
result = bp.part
```

### Industrial Design Mode — escape primitive stacking

For **complex visible exterior forms** (named characters, vehicles, consumer
products, electronics, anything where shape recognizability matters), `Box +
Cylinder` stacking caps the result at "high-quality pixel art." To produce
something that reads as designed rather than assembled, switch into
**industrial design mode**: build from a skeleton, generate solids by lofting
or sweeping between profiles, apply large fillets, and add details only after
the silhouette is correct.

**Activate when:** the user names a real product, character, or vehicle, or
says "make it look like a …" / "designed" / "smooth" / "rounded." Skip when
the user asks for mechanical brackets, fixtures, prototypes, or massing
studies — primitive stacking is fine there.

**Workflow:**

1. Plan landmarks (anchor Z heights, half-widths) as **named constants**.
   This lets later iterations adjust proportions in one place.
2. Build silhouette + skeleton first; verify the 4-view contact sheet reads
   correctly before adding detail.
3. Replace tapered or curved bodies with `loft` / `sweep` / `revolve` —
   **not** stacked boxes that imitate curves.
4. Apply `fillet` aggressively (radius 5–20mm) on visible edges. Apply LAST,
   after all booleans.
5. Mirror symmetric parts with `mirror(part, about=Plane.YZ)` — half the
   code, guaranteed symmetry.

**Hard rule:** if your iteration script is mostly `Box(...) + .moved(...)`
calls for a visible character/vehicle/product, stop and replace the major
exterior masses with one of the curve patterns below.

### High-level helpers — prefer these over hand-rolled boilerplate

`cad.execute_build123d` pre-injects these functions into your namespace (do NOT
import or redefine them). They wrap the error-prone BuildSketch/Plane/loft/sweep
boilerplate that LLMs routinely break, so you get smoother forms **and** fewer
failed builds. Each takes `label=` / `color=` and returns a `Part`:

| Helper | Use for | Signature |
|--------|---------|-----------|
| `lofted_stack(sections)` | torsos, cabs, fuselages, tapered bodies | sections = list of `(z, r)` circle / `(z, w, d)` rounded-rect / `(z, w, d, corner_r)` |
| `rounded_box(l, w, h, radius, edges=)` | designed enclosures (vs hard Box) | `edges="all"` or `"vertical"` |
| `capsule(radius, length, axis=)` | arms, legs, limbs, rounded pins | `axis` ∈ `"X"/"Y"/"Z"` |
| `tapered_cylinder(r_bot, r_top, h)` | necks, nozzles, tapered legs | — |
| `swept_tube(path_points, radius)` | pipes, handles, exhausts, cables | `path_points` = list of `(x,y,z)` |
| `revolved_profile(profile_points)` | bottles, vases, wheels, axisymmetric | `profile_points` = list of `(r, z)`, auto-closed to Z axis |
| `organic_blend(solids, radius)` | merge parts into ONE smooth body | fuses + fillets the joins; auto-degrades radius if infeasible — reported in `helper_adjustments` |
| `naca_airfoil(chord, thickness, span=)` | wings, fins, blades, struts | symmetric NACA 4-digit section (Abbott & von Doenhoff thickness equation, open TE), chord +X from the leading edge at X=0, extruded along **+Y** from Y=0 (`span` default = chord); `loft` two for a tapered wing |
| `fuselage_profile(length, max_diameter, nose_frac=, tail_frac=)` | aircraft/rocket bodies, pods | revolved body: rounded nose, constant mid, tapered tail (axis = Z) |
| `wheel(rim_radius, tire_radius, width)` | vehicle wheels, pulleys, rollers | disc with central axle bore; outer radius = `rim_radius + tire_radius`, axis = Z |
| `ribbed_plate(length, width, thickness, rib_count=, rib_height=)` | brackets, base plates, panels | flat plate + N stiffening ribs on top; bottom at Z=0 |
| `tube(outer_radius, inner_radius, length, axis=)` | pipes, bushings, sleeves, standoffs | hollow cylinder; bore runs full length; `axis` ∈ `"X"/"Y"/"Z"` |
| `hex_prism(across_flats, height, axis=)` | nut blanks, hex standoffs, hex stock | hexagonal prism; `across_flats` = wrench size (flat-to-flat) |
| `spur_gear(module, teeth, width, bore=, key_width=, key_depth=, shift=)` | spur gears, toothed shafts | true involute flanks, axis Z, a tooth on +X; `key_depth` = keyway in the hub (DIN 6885 t2). Mesh: centre distance `module * (z1 + z2) / 2` along X, the second gear turned by `180 / z2` degrees if `z2` is even |
| `chamfered_box(length, width, height, chamfer_size, edges=)` | machined enclosures/housings with broken edges | angular counterpart to `rounded_box`; `edges="all"` or `"vertical"` |
| `l_bracket(length, width, height, thickness, fillet_radius=)` | L-shaped mounting brackets/angles | base plate (+X) + vertical wall (+Z) joined at X=0; optional rounded interior corner; bottom at Z=0 |
| `housing(length, width, height, wall=, fillet_radius=, open_top=, floor=)` | gearbox/pump bodies, electronics enclosures, valve bodies | designed shell (vs raw `Box−Box`): `wall`-thick walls (corners included — the cavity corners are rounded at `fillet_radius − wall`) + **broken (filleted) outer edges**, optional open top (cover mates there) + solid floor; bottom at Z=0 |
| `boss(diameter, height, hole_dia=, axis=)` | bearing seats, screw/insert bosses, standoffs | cylinder + optional concentric bore; base at origin along `axis`. Union onto a wall for a bearing seat (bore = bearing OD) |
| `rib(length, height, thickness, fillet_radius=)` | stiffening gussets where a wall meets a plate | right-triangle gusset in X-Z (thickness on Y, centred); right angle at origin, legs +X / +Z |
| `mounting_tab(length, width, thickness, hole_dia, fillet_radius=)` | mounting feet/lugs on a housing | flat plate, rounded outer corners + central bolt hole; bottom at Z=0 |
| `centered_on(part, ref, axes=)` | position a part relative to another (vs guessing `Location`) | moves `part`'s bbox center onto `ref`'s, on the chosen `axes` ("xyz" subset) |
| `offset_from(part, ref, dx=, dy=, dz=)` | place a part at a known offset | part center at `ref` center + (dx,dy,dz) |
| `coaxial(part, ref, axis=)` | shaft-in-bore / boss-on-hole alignment | matches the two cross-axis center coords to `ref` (keeps position along `axis`); validate with a `concentric` mate |
| `stack_on(part, ref, gap=, center=)` | cover on a housing, part on a face | part's bottom sits on `ref`'s top (+Z) + `gap`, XY-centered; validate with a `coincident` mate |

**Standard and purchased parts.** In `cad.execute_build123d` code, `fastener`, `bearing`, `gear`, `thread`, `pipe`,
`flange` and `sprocket` are ready to use (bd_warehouse, standard dimensions), and
`import_step(path)` places a purchased part from its STEP file:
```python
screw = fastener.SocketHeadCapScrew("M8-1.25", length=20, simple=True)
screw.label = "screw_m8"          # generate_bom lists it with its designation
```

**Impossible inputs are refused; substitutions are reported.** A non-positive
or contradictory dimension (`tube(..., length=0)`, `mounting_tab` with
`hole_dia >= min(length, width)`, `naca_airfoil` with `thickness >= chord`, …)
raises a `ValueError` naming the parameter, instead of an anonymous OCCT
exception or — as several did — a zero-volume, mirrored, or hole-less solid.
When a helper builds something other than what was asked because the request
is geometrically tight (a radius clamped below half the smallest side, a fillet
that OCCT could not make, an `organic_blend` that fell back to a smaller radius
or left the join unfilleted), the build still succeeds and the response carries
`helper_adjustments: [{helper, label, parameter, requested, applied, reason}]`
(on `cad.execute_build123d`, `cad.edit_parameter`, `cad.replace_part` and
`cad.remove_part`). An edit whose new value a helper clamped reads as
`identical` in `regression_diff`; this is where it says why.

```python
# A humanoid torso + symmetric arms + blended head — no BuildSketch boilerplate:
torso = lofted_stack([(0,120,80),(200,150,90),(392,60)], label="torso")
arm_L = capsule(8, 120, label="arm_L").moved(Location((-90,0,300)))
arm_R = mirror(arm_L, about=Plane.YZ); arm_R.label = "arm_R"
head  = Sphere(45).moved(Location((0,0,440)))
result = organic_blend([torso, head], 12, label="body")  # smooth neck join
result = Compound(children=[result, arm_L, arm_R])
```

### Curve patterns — copy + adapt (when a helper doesn't fit)

**Tapered body via loft** (truck cabs, helmet crowns, conical housings):
```python
from build123d import *
with BuildPart() as bp:
    with BuildSketch(Plane.XY.offset(0)) as s1:
        RectangleRounded(200, 100, radius=10)
    with BuildSketch(Plane.XY.offset(100)) as s2:
        RectangleRounded(170, 90, radius=14)
    loft()  # smooth taper between the two sketches
result = bp.part
```

**Revolved profile** (bottles, vases, bell housings, axisymmetric parts):
```python
from build123d import *
with BuildPart() as bp:
    with BuildSketch(Plane.XZ) as s:
        with BuildLine() as l:
            Spline((0, 0), (30, 20), (40, 50), (35, 80), (40, 110))
            Line((40, 110), (0, 110))
            Line((0, 110), (0, 0))
        make_face()
    revolve(axis=Axis.Z)
result = bp.part
```

**Swept profile along a 3D path** (exhaust pipes, handles, cable routing):
```python
from build123d import *
with BuildLine() as path:
    Spline((0, 0, 0), (0, 20, 50), (0, 40, 100), (0, 30, 130))
with BuildPart() as bp:
    with BuildSketch(Plane(origin=path.line @ 0, z_dir=path.line % 0)) as prof:
        Circle(8)
    sweep(path=path.line)
result = bp.part
```

**Aggressive fillet for designed feel** — apply LAST, after all booleans:
```python
from build123d import *
with BuildPart() as bp:
    Box(100, 60, 40)
    fillet(bp.edges().filter_by(Axis.Z), radius=12)       # vertical edges
    fillet(bp.edges().group_by(Axis.Z)[-1], radius=4)     # top edges
result = bp.part
```

**Mirror for symmetric parts** — build one half, mirror the other:
```python
from build123d import *
left_arm = Box(40, 60, 100).moved(Location((-110, 0, 200)))
left_arm.label = "left_arm"
right_arm = mirror(left_arm, about=Plane.YZ)
right_arm.label = "right_arm"
result = Compound(children=[left_arm, right_arm])
```

**Named landmarks** — define proportions once, reference them everywhere:
```python
from build123d import *
# Landmarks (mm) — change here, the whole body re-proportions
HIP_Z, SHOULDER_Z = 232, 392
HIP_HALF, SHOULDER_HALF = 55, 150

with BuildPart() as bp:
    with BuildSketch(Plane.XY.offset(HIP_Z + 30)) as base:
        Rectangle(HIP_HALF * 2 + 20, 90)
    with BuildSketch(Plane.XY.offset(SHOULDER_Z)) as top:
        Rectangle(SHOULDER_HALF * 2, 80)
    loft()
result = bp.part
```

### Engineering Mode — well-formed mechanical parts

Counterpart to Industrial Design Mode. Activate when the user names a
**mechanical/engineering part** that downstream tools will need to
understand — `bracket`, `housing`, `enclosure`, `manifold`, `fixture`,
`frame`, `mount`, `flange`, `chassis`. These parts are usually destined
for CNC/3D-printing or FEA, so structure (named features, manufacturable
geometry, protected mounting interfaces) matters as much as silhouette.

Use the **canonical feature vocabulary** from
`aieng/src/aieng/schemas/feature_graph.schema.json` for part labels — the
`_topology_to_feature_graph` heuristic in the workbench recognizes these
names and tags them with semantic intent in the feature graph an agent
can query later:

| `.label` to use | Semantic role |
|---|---|
| `base_plate`, `back_plate`, `mount_plate` | Primary load-bearing flat body |
| `mounting_hole` / `mounting_hole_pattern` | Bolted interfaces — **protected**, don't modify casually |
| `rib`, `rib_<N>` | Stiffeners on plates / shells |
| `boss`, `boss_<name>` | Localized features carrying threaded inserts / screws |
| `flange` | Mating face for bolted assembly |
| `interface_face`, `load_interface` | Where external loads or other assemblies attach |
| `wall`, `wall_<face>` | Enclosure side walls |
| `cover`, `lid` | Removable enclosure top |

**Manufacturing rules to honor** (`cad.critique` selects rule packs by process;
CNC aluminium is the default):
- Minimum wall thickness ≥ **3 mm** (CNC), ≥ **2 mm** (sheet metal), ≥ **1.2 mm** (FDM), ≥ **0.8 mm** (SLA), ≥ **1 mm** (metal print).
- Minimum internal corner radius ≥ **2 mm** (CNC), ≥ **0.5 mm** (sheet metal), ≥ **1 mm** (FDM), ≥ **0.4 mm** (SLA).
- Minimum hole-edge distance ≥ **2 × hole radius**.
- Through-holes prefer multiples of standard drill sizes for CNC/sheet metal; additive processes skip this check.
- Avoid undercuts unless the user explicitly asks for them (machinable from one side).
- No sealed cavity in a milled, cast, sheet, resin-printed or metal-printed part. An edit that
  creates one is reported in its `critique_diff` as `closed_cavity`. Tell the user.

**Say once how the part is made (`made_by`).** When the user says "we mill it" or
"we print it", pass `made_by {process}` with the next `cad.execute_build123d` or
`cad.edit_parameter`. It is stored beside the package, so undo and rebuilds keep
it. From then on:
- every edit's `critique_diff`, and a rewrite with `mode: "replace"`, uses that
  process and names it in `process`; so does `cad.critique` when you pass none;
- for `cnc` with `tool_diameter_mm` (the smallest cutter used) and `directions`,
  each edit also returns `cutter_access`. If every sampled point was reachable
  before the edit and one is not now, the finding `cutter_access` names the
  point. A round hole no wider than the cutter that runs along a direction
  counts as drilled and is not checked, including what lies above its mouth.
  `unknown` means not judged, for example above 40000 triangles or for a very detailed shape;
- without a record CNC milling is assumed. `ask_how_made` appears only when an
  edit adds a finding that 3D printing would judge differently: ask then.

`cad.critique` accepts `process: cnc | sheet_metal | casting | fdm | sla |
metal_print` (laser powder bed). Each pack changes
which thresholds trigger a finding; the finding itself reports the pack name and
thresholds used. Explicit `min_wall_mm` or `min_corner_radius_mm` overrides the
selected pack. This is a deterministic heuristic audit, not a GD&T solver.

**Workflow:**
1. Decompose the part into named features (base_plate + holes + ribs +
   bosses + interfaces) **before** writing code. State each feature's
   role explicitly in a brief plan.
2. Build with the canonical labels above — the resulting topology and
   feature_graph then carry engineering semantics that the user (and
   downstream FEA tools) can introspect.
3. Apply the manufacturing rules during sizing — pick wall thicknesses
   and hole spacings that respect them.
4. Once geometry is in, call `cad.critique` (engineering mode) to get a
   deterministic audit against the same rules. The critique walks the
   feature graph and reports violations.
5. For parts destined for FEA, also fix mounting interfaces and load
   surfaces explicitly (the user usually wants these `@face:` pointers
   to drive `cae.apply_setup_patch`).

Example — a CNC bracket with two named ribs and a 4-bolt mounting
pattern (this is the same intent encoded in
`aieng/examples/definition_simple_bracket.yaml`, expressed as code):
```python
from build123d import *

with BuildPart() as bp:
    Box(120, 80, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
    # 4 mounting holes — 10mm dia, on a 90x50 pattern, ≥ 2× r from edges
    with Locations((45, 25, 0), (-45, 25, 0), (45, -25, 0), (-45, -25, 0)):
        Hole(radius=5, depth=8)
    fillet(bp.edges().filter_by(Axis.Z), radius=4)  # preferred 2mm+ corner
base_plate = bp.part
base_plate.label = "base_plate"
base_plate.color = Color(0.55, 0.62, 0.70)

# Named rib — fits the canonical type so feature_graph tags it as `rib`
rib = Box(60, 5, 25, align=(Align.CENTER, Align.CENTER, Align.MIN))
rib = rib.moved(Location((0, 0, 8)))
rib.label = "rib_main"
rib.color = Color(0.55, 0.62, 0.70)

result = Compound(children=[base_plate, rib])
```

### Structural FEA (CalculiX)

Linear static analysis pipeline — see workflow C below.

**Analysis types (`analysis_type`).** The solver deck and result extraction are
analysis-type-aware. Set `analysis_type` in the CAE setup (via
`cae.apply_setup_patch`, written to `simulation/solver_settings.json`); the deck
generator emits the matching CalculiX step and `cae.run_solver` routes result
extraction to the right file:

| `analysis_type` | Step card | Required inputs | Results file | Key metrics |
|---|---|---|---|---|
| `static` (default) | `*STATIC` | material, **loads**, constraints | `.frd` (DISP/S) | `max_displacement`, `max_von_mises_stress` |
| `modal` / `frequency` | `*FREQUENCY` + `num_modes` (default 10) | material (**+ density**), constraints — **no loads** | `.dat` | `natural_frequencies_hz`, `first_natural_frequency_hz` |
| `buckling` / `buckle` | `*BUCKLE` + `num_factors` (default 5) | material, **loads** (reference), constraints | `.dat` | `buckling_factors`, `lowest_buckling_factor` |
| `thermal` / `heat_transfer` | `*HEAT TRANSFER, STEADY STATE` | material (**conductivity**), temperature constraints (**`*BOUNDARY` DOF 11**) and/or convection (`*FILM`); heat optional | `.frd` (NDTEMP) | `max_temperature`, `min_temperature` |
| `thermal_structural` with `thermal_cycle` | `*UNCOUPLED TEMPERATURE-DISPLACEMENT, DIRECT` | steady inputs below plus density, specific heat, reference temperature and temperature curves | `.frd` per increment | sampled peaks and `thermal_cycle.samples` |
| `thermal_structural` / `thermal_stress` | `*UNCOUPLED TEMPERATURE-DISPLACEMENT, STEADY STATE` | material (**conductivity + elastic + expansion**), temperature constraints (DOF 11) **and** structural constraints (DOF 1-3) | `.frd` (NDTEMP/DISP/S) | `max_temperature`, `max_displacement`, `max_von_mises_stress` |

For a `thermal` analysis the material carries `thermal_conductivity_w_mk` (W/m·K,
numerically equal to the consistent mm-tonne-s value), temperature BCs are written
as ordinary boundary conditions on **DOF 11** with the fixed temperature as their
`value` (e.g. `{target: "@face:...", dof_start: 11, dof_end: 11, value: 100}`), and
an optional concentrated heat flux is a load on DOF 11 (`*CFLUX`). A steady-state
field needs a place where heat leaves: a temperature BC or convection. With
temperature BCs **no load is required** (like modal).

A **`thermal_structural`** analysis adds thermal-expansion stress: it needs a
material **expansion** coefficient (`thermal_expansion_per_k`, plus `elastic` and
`conductivity`), an optional `reference_temperature` in `solver_settings` (the
strain-free temperature, default 0), **and** both temperature BCs (DOF 11) and
structural BCs (DOF 1-3) — fix the part so its restrained thermal growth produces
stress. It runs CalculiX `*UNCOUPLED TEMPERATURE-DISPLACEMENT` (solve temperature,
then the displacement it induces) and returns temperature, displacement and von
Mises stress in one pass.

For heating and cooling, use `thermal_structural` with `thermal_cycle` in
`simulation/solver_settings.json`. Set `reference_temperature` to the initial
uniform temperature in °C. Add `density_kg_m3` and `specific_heat_j_kg_k` to
the material. For example, with a 20 °C start and a MOTOR temperature boundary:

```json
{"time_step_s": 5, "temperatures_c": {"MOTOR": [[0,20], [60,70], [120,35]]}}
```

This is the value of `thermal_cycle`. Each named set needs a DOF 11 boundary
at the initial temperature. Curves start there at zero seconds, interpolate
linearly between grid points and end together within 100 increments. Other
prescribed temperatures stay at the reference. Read `thermal_cycle.samples`
from the pipeline. Compare signed displacement toward the stop at each
`time_s`, accounting for motion of the reference. Report the worst sampled
time and residual gap. Missing samples cannot establish clearance, and the
peak between samples can be larger.

**These five are the whole list, and the boundary is by QUESTION, not only by
card.** A request this generator cannot express is refused rather than aliased:
`analysis_type` used to be free text, so `"fatigue"` was accepted, silently
mapped to `static`, emitted as a `*STATIC` step and returned stamped
`executed_solver_result` while `solver_settings.json` still said `fatigue`.
Deck generation now refuses an unrecognized value (naming the supported set)
and the tool schemas carry an enum. An ABSENT value still means `static` —
that is a default, not a substitution.

**Fatigue and durability are not here at all.** There is no cyclic load, no
cycle count, no required life, and the material library carries no endurance
limit or S-N curve — so nothing downstream could compute a life even if a tool
asked. A peak-stress result at the top of a cycle is not a durability answer,
and `opt.sizing_sweep` ranking thicknesses against **yield** is not one either,
however real its solves are. Say so rather than handing over the sweep's
millimetre number: a cold-start agent trial identified that substitution as the
most likely wrong answer this toolset can produce with a perfect credibility
stamp on it.

Honesty boundary: steady conduction and one-way thermal stress with steady
or prescribed transient temperatures. Convection takes the film coefficient it is
given: no air flow is calculated. No radiation, temperature-dependent
properties or fully-coupled (two-way) thermomechanics.

Honesty boundary: modal results are **linear undamped** natural frequencies (no
damping / prestress); buckling results are **linear (eigenvalue / Euler)** load
factors (`critical load = factor × applied reference load`) — no imperfection
sensitivity or post-buckling. The simulation-readiness report
(`simulation_readiness.py`) reflects the analysis-type-aware required inputs (a
modal request does not flag missing loads; a buckling request does). Modal needs
material **density** for the mass matrix and uses a consistent mm–tonne–s unit
system for physically-meaningful Hz. NAFEMS-style reference cases
`cantilever_modal` (first natural frequency) and `column_buckling` (Euler factor)
verify these paths — see `aieng/docs/nafems_vv_cases.md`.

**Element order — quadratic (C3D10) by default, and why it matters.**
`cae.generate_mesh` emits **second-order tetrahedra**. Linear tets (C3D4)
shear-lock in bending and are far too stiff unless the mesh is very fine through
the thickness, so they under-predict stress — the *non-conservative* direction.
Measured on the #368 cantilever at the same 6 mm size (theory: 0.1451 mm tip /
15.0 MPa root):

| elements | tip deflection | root stress |
|---|---|---|
| C3D4 (linear) | 0.0786 mm — **54%** of theory | 7.20 MPa — **48%** of theory |
| C3D10 (quadratic) | 0.1438 mm — 99% | 14.49 MPa — 97% |

Pass `element_order=1` only for a deliberately cheap/coarse pass; the accuracy
verdict then says the result is not trustworthy for bending.

**Read `accuracy` before quoting a stress.** Every `cae.generate_mesh` response
and `mesh_metadata.json` carries an `accuracy` block: `band`
(`reliable`/`marginal`/`unreliable`), `elements_through_thinnest`,
`min_elements_required`, a plain-language `reason`, and a
`recommended_action`. It counts elements across the **thinnest solid** — the
wall a bending gradient actually has to be resolved through — against an
order-dependent bar, and names the body that governs
(`governing_body`, `measured_on: "thinnest_body"`):

```
~1.7 order-2 element(s) through rib_main (5 mm thick) meets the 1.5-element bar
```

Judging the whole-model bounding box instead was optimistic in exactly the
canonical case: on a 120×80×6 mm plate carrying a 25 mm rib, the bbox's smallest
dimension is 29 mm (plate + rib), so a 3 mm mesh read as ~9.8 elements
"through the thinnest extent" and a `reliable` band while the load-bearing plate
carried 2. A package with no solids in its topology falls back to the bounding
box (`measured_on: "model_bounding_box"`).

An `unreliable` band means the stress is likely UNDER-predicted; do not present
it as a result. This is still a bounding-box heuristic per body — a thin feature
that is not axis-aligned is not captured — and **not** a convergence study:
`cae.mesh_convergence` remains the real answer, and the `reason` says so.

**A hollow body gets no band at all (`band: null`, `measured_on:
"not_determined"`).** A bounding box overstates the thin direction of a hollow
body by however hollow it is, so the per-body fix above does not reach one.
Measured on a 3 mm-walled `housing()` at a 6 mm mesh: `thinnest_extent_mm: 40`
— the OUTER envelope of the shell — and therefore `band: "reliable"`,
`reliable_for_bending: true`, while roughly **0.5** elements crossed the real
wall. The downgrade the band exists to trigger was unreachable for every
thin-walled part, which is the shape `housing()` is for.

The check is a **contradiction between two proxies**, not a shape classifier:
`2 x volume / area` is the wall thickness of a thin shell, and when it falls
below half of what the SAME box would give if it were solid
(`1 / (1/dx + 1/dy + 1/dz)`) the box cannot be a wall. The housing lands at
2.92 mm against 18.5 mm (ratio 0.16) and is refused; any solid box scores 1, a
slender beam ~1 and a tapered gusset 0.84, and they keep their box verdict.
(Comparing with the box's smallest side instead refused every chunky solid —
a square bar's `2V/A` is half its side, a cube's a third: a 200 x 20 x 20 mm
cantilever got `band: null`.) Neither proxy is trusted for the refused case — the response reports both
numbers and points at `cae.mesh_convergence`. A body with no recorded volume
keeps the old behaviour: absent evidence is not evidence of hollowness.

**What the post-processed numbers are.** Verified against unedited CalculiX
2.23 output (`aieng/tests/fixtures/frd_ccx_2_23/`) and, for the GCI, against
Celik, Ghia, Roache & Freitas (J. Fluids Eng. 130(7):078001, 2008), Table 1:

- The FRD stress block is `SXX SYY SZZ SXY SYZ SZX`; derived fields read it by
  component **name** (`field_derivation.stress_tensor_from_frd`). Reading it by
  position as `(Sxz, Syz)` left von Mises right and every principal-stress
  field wrong (up to 29% of peak von Mises per node on real packages).
- `max_von_mises_stress` is the max over **nodes** of von Mises formed from
  ccx's nodal stresses — integration-point values extrapolated and averaged
  over adjacent elements. The metric's `basis` says so; the unaveraged peak at
  a concentration is higher.
- Eigenmode steps are not physical results. A modal FRD reports
  `natural_frequencies_hz` from each mode's step header; a buckling FRD reports
  `buckling_factors` only when the analysis type is known (ccx writes `*BUCKLE`
  modes as the generic "user named" step type). Package extraction
  (`cae.extract_solver_results`, `cae.compare_runs`) reads it for a RUN's FRD
  from that run's `solver_run.json`, else `simulation/solver_settings.json`; an
  external `frd_path` stays unknown (the current settings do not describe a
  file from elsewhere) and keeps its warning. Before this, a
  modal FRD yielded "max_displacement 226 mm / max_von_mises 97,163 MPa" on an
  unloaded beam.
- `max_temperature` / `min_temperature` carry `unit: "as_applied"`: CalculiX
  has no temperature unit, so the value is in the scale (degC or K) of the
  applied temperature BCs. It used to be stamped "K" whatever was applied.
- `cae.mesh_convergence` computes h from the **realized element count**
  (Celik Eq. 1), not the requested Gmsh size — measured, a nominal r = 2
  realized 1.45-2.06 — and reports `h_basis`. A series whose change grows
  under refinement is `diverging_not_converged` (it used to read `converged`
  with p = -1 and a negative GCI); r < 1.3 is warned; a "converged" verdict
  outside the asymptotic range is qualified. Two requested sizes that realize
  the SAME mesh are `repeated_grid` — refused, never counted as agreement.
- `cae.compare_runs` compares eigenvalue lists mode by mode
  (`natural_frequencies_hz[mode_3]`), by the solver's mode numbering — not by
  tracked mode shape, so a mode swap between runs is not detected.
- `/fields/{name}?load_case_id=` selects the FRD step by its header; a step
  without that field is refused (`404 field_not_in_load_case`), not served
  another step's field.
- `cae.extract_field_regions` takes the top percentile, which always selects
  something. Read `field_statistics.near_uniform` / `peak_to_median_ratio`
  before calling a cluster a hot spot. Each cluster names `cae_target_ref` —
  the boundary condition / load whose node set holds its peak — and a
  `feature_ref` only when that target's mapped faces all lie on one named part
  in the feature graph. The mapping's target id was once reported as the
  `feature_ref` itself ("near feature bc_001"), which the recommendation chain
  then passed on as a `featureId` to edit. The node sets come from the deck of
  the run the FRD belongs to, and are used only when that deck's node
  coordinates match the FRD's: the source deck is re-synthesised from the
  CURRENT mesh, so after a remesh an earlier run's FRD attributed two different
  bolt holes to `bc_001`. A run's sets are read through what the run recorded
  (`deck_provenance.json` `setup_nsets` + `setup_bindings`), not the current
  `cae_mapping.json`; a run recorded before `setup_nsets` existed uses the
  current mapping only if it still reaches exactly the run's recorded targets.
  `source_frd` is the FRD's package path when it came from the package
  (`simulation/runs/<id>/outputs/result.frd`), and the supplied file's name for
  an external FRD — not always an archive member.
  `location` is the cluster centroid; `peak_location` is the node carrying the
  peak. Measured on the bracket trial, the max stress before an 8 -> 12 mm edit
  sat at the rib root and after it at a corner of the loaded rib-top face, so a
  max-to-max percentage compares two different places. Read `peak_location`
  before quoting one. The pipeline warns in
  `change_since_previous_run.warnings` when the two peaks are more than one
  element apart, or when the new one is `singular`. On a hook of unchanged shape,
  mesh sizes of 2.4, 2.5 and 2.6 mm gave peaks of 0.198, 0.211 and 0.195 MPa.

**The interior is meshed with gmsh's HXT, or Frontal-Delaunay if HXT leaves a bad element.**
Frontal overfills long parts: a 400 mm channel at 2.5 mm got 265,230 elements and
took 93 s, against 139,400 and 38 s with HXT, for a displacement 0.1 % apart. HXT
failed on 4 of 70 STEP parts that Frontal meshed. HXT puts 12 elements around every
circle: without them the stress at an M3 hole in a 6 mm plate came out 13 % lower. A folded or flat HXT element is not
repaired; Frontal and the repairs below take over. `mesh_metadata.json` names the one
used (`algorithm_3d`). Recipes, sizing and convergence studies, refined faces and
strict repairs keep Frontal. Sizing studies also put 12 elements around a circle, and
their convergence check raises that number as the size shrinks.

**Small details can be left out before meshing (`cae.analyze_step`
`remove_below_mm`).** [`step_simplify.py`](aieng-ui/backend/app/step_simplify.py) drops
holes, recesses and raised details whose opening and width are within the limit. It
drops their faces and the openings in the faces around them, so every other surface
stays exact and no solids are cut. Stays: a detail that `fix` or `load` uses, a hole
that another solid reaches into, a hole that is the only way into a cavity, roundings,
and slots longer than the limit. Offer it when meshing fails or takes long, and tell the
user what `simplified` lists. After the solve, `stress_check` multiplies the stress at
each place by 3.06, the most that a small round through hole can add to the von Mises
stress, and `need_a_look` names the places that could exceed the solved peak. Solve with
those details before judging strength. The project's report lists them too.

**Inverted elements are repaired or refused at mesh time.** `setOrder(2)`
curves boundary mid-side nodes onto the CAD surface, and next to small holes
and fillets that can fold an element inside out — measured on a plate with M3
holes and 1 mm fillets: 26 inverted tets at a 3 mm mesh, `cae.generate_mesh`
reported success, and ccx aborted with `nonpositive jacobian`. The mesher now
checks gmsh's scaled Jacobian (`quality.jacobian`). If any quadratic element is
inverted, it re-meshes with 12 elements per circle (`curvature_retry`). If
`cae.generate_mesh` still finds one, Netgen rebuilds the interior and the result
is kept only when the curved surface mesh is unchanged (`netgen_retry`). Measured
on a plate with 40 pins at 3.4 mm: 93 inverted, then 1, then 0. If one still
remains, gmsh's high-order optimizer moves nodes along the CAD surfaces without
adding elements (`fold_optimization`). It runs in a child process, because a
failure ends that process, and for at most 30 s. It unfolded six of six recorded
parts that the first two steps had left folded.

A round boss flush with a side face touches its edge in two vertices at one place,
which gmsh refuses at every mesh size. The mesher then heals the geometry
(OpenCASCADE `healShapes`; refused if a solid's volume changes) and meshes again.

A mesh without a fold can still hold a flat element (almost no volume), which the
quality check refuses. `cae.generate_mesh` then runs the same Netgen step, also
after each remesh.

What remains is judged at the four points where CalculiX evaluates a C3D10. If
one is not positive, `cae.generate_mesh` halves the element size near the folded
elements only, up to three times (`fold_retry`, stopping above 100,000 elements),
then refuses with `code: "inverted_elements"`. The rest of the part keeps the
requested size. The pipeline reports this as `mesh.refined_near_folds`. Collapsed
elements (almost no volume) left by these retries are refined in the same way. A fold elsewhere in the element is accepted
with a `folded_c3d10` warning and its `locations_mm`; the pipeline repeats them
in `mesh.folded_elements`. `folded_element_distance_mm` in `stress_peak` means
the peak is within one element size of a fold: do not quote it without a finer
mesh. Measured on seven public STEP parts, each before and after one edit: 14 of
14 solved at the first size tried, and all 14 also mesh at twice that size. Straightening the folded elements of eight of
those meshes changed no displacement by more than 0.01 % and no stress by more
than 2.5 % of the peak.

Sizing sweeps, DOE and convergence studies use the same rule. They warn when a
stress peak lies beside a fold (`mesh_accuracy.jacobian.peak_beside_fold`), and a
sweep never recommends such a variant on a stress limit or for least stress. A
sweep also solves near-folded elements that its local repair could not fix
(`local_tet_patch.status: "unresolved"`) if all four points are positive.
Recipes still refuse every fold.

**How a setup reaches the nodes.** A face's node set is the nodes of the gmsh
mesh surfaces that make up that face (`binding_method: "mesh_surface"`), read
from the per-CAD-surface element sets gmsh writes into `mesh.inp`; on a plane
the matched surfaces must also add up to the face's AREA, so a flush cap of
another solid sitting in a ring face's hole is not absorbed into it. Two
matches are refused with NO nodes rather than approximated:
`internal_surface` (the face is a glued interface between bodies, inside the
material) and `ambiguous_surface` (more than one combination of surfaces fits);
the empty set is then refused at deck generation. Only when no mesh surface
matches at all is the old tolerance band used (`geometric_band`, restricted to
free-boundary nodes) — the band caught nodes up to 1.83 mm INSIDE a 10 mm bar.
`binding_methods` is returned by every source-deck synthesis, including the
`up_to_date` one. A total force on a face is applied as the
**traction-consistent** nodal split over the face's element faces (`∫ N_i dA`
on the actual quadratic face: corners 0 and mid-sides A/3 when flat, the real
integral when gmsh has curved it onto a hole or fillet), not an equal share per
node: the equal share put the peak von Mises stress of a uniform-tension patch
test at +295 % of the exact F/A. A **pressure** load (`type: "pressure"`,
`pressure_mpa`, positive pushes into the face) is emitted as ccx `*DLOAD`
face pressures and follows a curved face's normal — it is what NAFEMS LE1
needs; a pressure with no finite `pressure_mpa` is refused, never read as
0 MPa. In a `thermal_structural` step loads are told apart by DOF: DOF 11 is a
heat flux (`*CFLUX`), DOF 1-3 a force (`*CLOAD`), and pressure a `*DLOAD`.
`cae.setup_static` splits one force over several faces by AREA and reports
`load_share_basis` (`area` / `single_face` / `equal` — the last only when a
face records no area, and then with a warning).
`aieng-ui/backend/tests/test_product_path_benchmarks.py` gates all of this
through the product path (patch test, cantilever, NAFEMS LE1, modal,
conduction) in the real-ccx lane.

**Not expressible yet:** a restraint or load on an EDGE or a point (NAFEMS
LE10's `u_z = 0` on the mid-plane line of its outer edge), and a pressure in a
pure `thermal` step (refused).

**An area split follows the faces after an edit.** Each entry of a force
`cae.setup_static` divided over several faces records `load_share_basis:
"area"` and the group's `total_force_n`, so its `value_n` is a derived quantity:
deck-time binding re-splits the total by the faces' CURRENT areas, after any
selector rebind. Measured on a 40 mm block lengthened to 80 mm (top face 800 ->
1600 mm², end face 200 mm²), 1000 N went from 800/200 N to 888.9/111.1 N; it
used to keep 800/200, a load distribution matching no geometry. Every change is
reported as `area_shares` in the source-deck synthesis and as a top-level
warning of `cae.generate_solver_input`; a face with no recorded area is
reported `not_recomputed` and keeps the authored share. Because the share is
derived, an area-split group is interchangeable for a selector rebind even when
its shares differ. A group whose phrase now picks ONE face is refused like any
other change of count (it used to bind every entry to that face). A setup
written before these fields existed has no recorded total and is used as
written; re-run `cae.setup_static` to give it one.

Forces on the same faces are summed into their resultant; after an edit it moves
only if every phrase that contributed still picks the same faces.

**A setup from another program (`from_file`).** `cae.setup_static {project_id,
from_file}` reads the material, supports and loads of an Abaqus or CalculiX `.inp`,
a Nastran `.bdf` or an Ansys `ds.dat` or `.cdb` and binds them to the faces of the project's part. The part's
geometry must be imported first, in the same position as the mesh. The file's mesh
is used only to find the faces; the workbench meshes the part again. The units are
taken from the size of the mesh against the part and checked against Young's
modulus. Whatever has no counterpart (contact, ties, supports on edges, a pressure
on part of a face) is named under `not_read` and nothing is stored:
show it to the user. Once they agree to leave it out, or on a substitute, call again
with `accept_not_read` set to that list; a `material`, `fix` or `load` given there
replaces the file's. `from_file.notes` says where the setup is only equivalent. The
file's name, checksum, units, notes, what was left out and what was replaced stay in
the package (`cae.setup_origin` in `aieng.agent_context`, and in the report). A file with several subcases or steps is refused with
their names; choose one with `file_case`. A step is read as the state at its end: loads and
supports of earlier steps count unless it replaces or drops them. Force on nodes that is not an even load is spread evenly
with the same total and moment, so stresses right at that face differ. Forces on up
to twelve single nodes become a `point_force` each. An Ansys Workbench project keeps
its solver input as `dp0/SYS*/MECH/ds.dat` in the `<name>_files` folder; the
`.wbpj` and `.mechdb` files are not read.

**Load types** are `force`, `pressure`, `heat_flux`, `gravity`, `torque`,
`remote_force`, `point_force`, `bearing`, `mass`, `heat` and `convection`; any other is refused by name.

| Load | Written as | Holds because |
|---|---|---|
| `gravity` | `*DLOAD, EALL, GRAV` | needs every material's density, else refused |
| `torque`, `remote_force` | `*CLOAD` from the traction `a + b × r` over the faces | same resultant as a distributing coupling (RBE3); the faces are not stiffened, and several faces act as one group |
| `point_force` | `*CLOAD` on the nodes of the element face that holds the point, by its shape functions | total and moment are exact and the mesh needs no node there. The stress at the point has no finite value: `stress_peak` names `concentrated_load`. A point off the face is refused |
| `bearing` | `*CLOAD` from a cosine pressure on the pushed side | a direction the surface cannot carry by pressure (e.g. axial) is refused |
| `mass` (`mass_kg`, `point_mm`) | modal: a 2 mm solid at the point, tied by `*EQUATION` to the average motion of the faces; otherwise its weight as a remote force | equipment adds inertia without stiffening its seat, and no dummy part gets into the STEP or the drawing. A static setup without gravity is refused |
| `heat` (`power_w`) | `*CFLUX` on DOF 11, spread over the faces | the nodes sum to the watts given |
| `convection` (`film_w_m2k`, `ambient_c`) | `*FILM` per element face | without `at` it covers every free face that has no heat, temperature or convection of its own |

`point_mm` is fixed in space: it does not move when an edit moves the face.

**Supports** are `fixed`, `sliding`, `symmetry`, `hinge` and `partial` (`{at, axes:
"xz"}`, the model axes the face cannot move along). A held direction that
is a coordinate axis is a plain `*BOUNDARY` DOF; any other (a slanted plane, a
cylinder's radius) is an `*EQUATION` per node, taken from the CAD surface as it is
when the deck is written, so it follows an edit. `*TRANSFORM` is not used: it would
also rotate every `*CLOAD` on the same nodes. When such a support is present, a
part that can still move as a rigid body is refused and the free motion named.
Topology optimization refuses these supports and every load that is not a force.
`tests/test_everyday_loads_and_supports.py` checks each against beam or shaft
theory with real CalculiX.

**A material per part.** `set_part_material` records the material on the named part
and it survives rebuilds. `cae.setup_static` copies it into
`parsed_materials.json` (`part_materials`), and deck synthesis writes one
`*SOLID SECTION` per material by matching each gmsh volume to its part (bounding
box and volume). It used to be recorded and ignored: a steel part under an
aluminium one was solved as aluminium with nothing reported. A part whose
material the setup does not carry is refused (`part_material_mismatch`: re-run
`cae.setup_static`), and so are overlapping parts with different materials. With
several materials no single yield strength applies, so no yield margin is
reported, and nodal stress at a joint averages both sides.

**Installing CalculiX.** `cae.run_solver` needs the `ccx` executable available at runtime.

- **Any platform with a wheel (recommended):** `pip install cad-ccx` into the
  backend's environment (CalculiX 2.23, GPL-2.0, run as a separate program; the
  package is unofficial). It is found automatically and needs no conda activation.

- **Windows + conda:** create a dedicated environment so installing
  CalculiX does not downgrade the main env's OpenSSL:
  ```powershell
  conda create -n calculix-env -c conda-forge calculix
  ```
  **That is normally all you need — `AIENG_CCX_CMD` is optional.** The backend
  auto-discovers a `ccx` inside a sibling conda env and builds the `conda run`
  launcher itself, so the solver works no matter which shell started the
  backend. Set the env var only to override that choice (a non-conda install, or
  several CalculiX envs and you want a specific one).

  To point the backend at a specific build, use the `AIENG_CCX_CMD` variable.
  **Use the `conda run` launcher form — it is the most reliable on Windows**
  because it activates the CalculiX environment so `ccx` can find its runtime
  DLLs:
  ```powershell
  $env:AIENG_CCX_CMD = "conda run -n calculix-env ccx"
  ```
  **Avoid pointing `AIENG_CCX_CMD` at a bare `ccx.exe` absolute path on Windows.**
  It passes detection but the executable, run outside its conda environment,
  fails to load its runtime DLLs and **crashes with a Windows access-violation
  code and no output** (prepending the env's `Library/bin` to PATH is *not*
  enough — full conda activation is required). `cae.run_solver` detects this
  crash signature and tells you to switch to the `conda run` form.
  The `conda run` launcher is resolved via `CONDA_EXE` / a `conda.exe` on PATH
  (usually present when uvicorn is launched from an activated conda shell);
  if it cannot be resolved, `cae.prepare_solver_run`'s `missing_items` message
  states exactly why. **The env var must be set in the same shell that launches
  `uvicorn`** (the backend process inherits it; a different shell will not). Do
  **not** install `calculix` directly into `aieng311` — it downgrades OpenSSL.

- **Linux/macOS:** use the system package (`apt install calculix-ccx`, `brew install calculix`)
  or a separate conda env. If `ccx` is already on the activated PATH, `AIENG_CCX_CMD` is optional.


**One resolver, one launch contract.** Every solver path (`cae.run_solver`,
`cae.run_simulation_pipeline`, `opt.sizing_sweep`, `opt.doe_sizing_study`,
`cae.mesh_convergence`, the design-study candidate solver) resolves ccx through
`resolve_ccx_command()` and launches it with an **explicit environment**. Both
halves are load-bearing on Windows:
- the resolver substitutes the launcher's **absolute** path, so a later PATH
  mutation cannot break the launch;
- gmsh corrupts the native Win32 environment block that child processes inherit
  (`PATH` loses even `System32`) while Python's `os.environ` stays intact, so a
  flow that **meshes and then solves in the same process** must hand
  `subprocess` an explicit `env=` or ccx fails to launch at all.

If you add a new solver invocation, use `simulation_runner._find_ccx()` +
`_subprocess_env()` rather than `shutil.which("ccx")`.

**Real-ccx V&V gate.** On a machine with CalculiX plus the optional CAD/mesh
stack installed, run the strict numerical gate with:

```bash
AIENG_CCX_CMD=ccx python scripts/run_real_ccx_verification_gate.py
```

The script runs the NAFEMS real-ccx tests plus the backend CAD→mesh→deck→ccx→FRD
integration test and fails if any selected test is skipped. Use
`--allow-skips` only for exploratory local checks.

The matching GitHub Actions workflow is
`.github/workflows/real-ccx-verification.yml`. It runs automatically on pull
requests and pushes to `main` that touch the solver/V&V paths — including any
`pyproject.toml`, because a dependency change can move the numbers just as
easily as a code change — and stays manually runnable via `workflow_dispatch`
for release verification. **Keep its path list current when a file moves**: a
glob that matches nothing is silently inert, and GitHub gives no warning.
Deleting the duplicate schema tree (#523) left the lane's old repo-root
`schemas/**` glob matching nothing, so editing a schema stopped triggering the
only lane that runs the package-conformance ratchet — and it went unnoticed
because the conformance PR happened to touch a different listed path.
`aieng/tests/test_workflow_path_filters_are_live.py` now fails on a dead entry. It is a **candidate** required check: promotion to a
branch-protection requirement is gated on observed runner stability and runtime
cost, not on outstanding calibration work (#373 is closed).

**`cae.prepare_solver_run` returns `recommended_next_calls`.** When the package is
not ready, the response includes a `recommended_next_calls` list. Each entry is
either a tool call (`tool`, `input`, `reason`) or an environment/action item
(`action`, `reason`). Present these as the next actionable steps. A tool entry can
be invoked directly; the solver itself (`cae.run_solver`) remains approval-gated
and is only recommended once every preflight item passes. If topology validation
reports stale face references that the recorded phrases do not recover, the
first recommendation names `ai_preprocessing.run_ai_preprocessing` and says to
re-run `cae.setup_static` with the same words first (no API key). That entry
carries `experimental_tool: true`: MCP clients list the tool only with
`AIENG_MCP_EXPERIMENTAL_TOOLS=1`.

**It checks the same two revisions the guards downstream of it check.** It used
to check neither, so after a parameter edit — called the documented way, with no
`run_id` — it defaulted to `run_001`, found that *baseline* deck present, and
measured:

```
ready_to_run  : True
missing_items : []
recommended   : cae.run_solver  input_deck_path=simulation/runs/run_001/solver_input.inp
```

That is the pre-edit deck. `stale_deck` refuses it, so no wrong number escaped —
but the answer was "ready", the recommendation was the one action guaranteed to
be refused, and the way forward went unnamed. The preflight now reports
`stale_mesh` and `stale_deck` in `missing_items` (with both revisions), exposes
them in the `preflight` block beside the revisions they were read from, and
recommends `cae.generate_mesh` first (a deck generated on the old mesh is
refused) and then `cae.generate_solver_input` under the **next free run id** —
from the same helper the deck generator's refusal quotes, so the two cannot name
different ids. A `None` revision on either side stays "cannot tell", never
"stale". The recommendation also no longer carries `overwrite: true`, which
AGENTS.md itself calls the option that destroys the earlier result.

**It also reads the setup back in engineering language (`setup_description`).**
The same response states what is actually bound — material, which face is held,
where the load acts with its magnitude and direction, and whether a mesh
exists — naming each face by surface type, area, normal and owning part rather
than by NSET id:

```
analysis: static
material: Al6061-T6 (E=69 GPa)
held (fixed, DOF 1-3): @face:face_005  plane  9600.0 mm²  normal=[0,0,-1]  on base_plate
load: 500 N along [0.00, 0.00, -1.00] on @face:face_008  plane  235.8 mm²  on rib_main
mesh: not generated yet
```

Use it to answer "what is set up in this project?" without running anything —
`cae.setup_static` echoes what *it* just bound, this reports what *is* bound.

**A load/BC targeting an `@face:` pointer is not a missing mapping.** Those
targets are bound automatically at deck generation (`normalize_cae_bindings`),
so the preflight reports them under `pointer_targets_pending_binding` and keeps
`nset_binding_valid` true instead of demanding a hand-written
`cae_mapping.json`. Only a pointer that resolves to **no face in the current
topology** — or a named NSET with no mapping — is still refused.

**Topology revision validation.** CAE loads and boundary conditions are bound to
`@face:*` pointers that live in `geometry/topology_map.json`. Every time AI
preprocessing writes `simulation/setup.yaml` and `simulation/cae_mapping.json`, it
records a `topology_hash` of the current geometry. When a CAD edit regenerates the
model, the old CAE mapping is automatically marked `stale` and the hash is
updated.

Before running the solver, both `cae.prepare_solver_run` and `cae.run_solver`
check the recorded hash and the existence of every referenced face. If they do not
match the current topology, the run is refused with code
`stale_topology_references` and a list of the stale or missing face IDs.

**Stable face ids across rebuilds.** Face ids are assigned by enumeration
order, and a topology-CHANGING edit (e.g. cutting a hole in an existing body)
makes OCCT re-enumerate — measured on the reference beam, `face_002` (the +X
load face) came back denoting the −Y side face. Since every binding (CAE
mappings, `@face:` pointers, assembly interfaces) rides on these ids, the CAD
write path (`topology_identity.stabilize_topology_face_ids`, called from
`_write_cad_artifacts` on every execute/edit/replace/remove) re-identifies
previously-known faces against the package's prior topology and keeps their
ids. Matching is conservative and two-tier: exact geometric identity first,
then unique surface-type + orientation among the leftovers; anything ambiguous
gets a **fresh id, and retired ids are never reused** — a stale binding to a
removed face must fail honestly, not silently hit whatever new face inherited
the number. Each write records the outcome in
`diagnostics/topology_id_stability.json` (`preserved` / `renamed` /
`fresh_ids` / `retired_ids`). Net effect: a CAE setup bound before a hole-cut
now **re-verifies as valid after it** instead of being refused or, worse,
silently mis-applied.

**Binding re-verification — evidence beats suspicion.** A hash mismatch (or the
`stale` flag that *every* CAD write sets) only means the geometry changed, which
is exactly what a parametric edit is supposed to do. Measured on the reference
beam: after a thickness edit **all six face ids still resolve**, yet the setup
was declared invalid — the blanket refusal that forced adaptive-rebind machinery
into every solver path, and that killed `cae.mesh_convergence` outright when one
path forgot to pass it.

So when a mapping is written, each bound face's **character** is recorded into
`simulation/cae_mapping.json` as `face_signatures: {face_id: {surface_type,
normal}}` (`project_io.annotate_cae_mapping_face_character`). Deliberately not
position or area — an edit is meant to move and resize faces. On the next check:

- every reference resolves **and** still matches its recorded character →
  `references_reverified: true`, the run proceeds, and a `reverification_note`
  records why;
- a reference is **missing**, or a face **changed character** (planar → cylinder,
  normal flipped) → refused exactly as before;
- a mapping written **before** `face_signatures` existed carries no evidence, so
  it keeps the old conservative refusal. Existence alone is not proof that an id
  still means the same physical face, and no silent loosening is applied to data
  that cannot be checked.

For batch/parametric workflows (`opt.sizing_sweep`, `opt.cae_evaluate_candidate`,
`solve_candidate_geometry`) the runner can attempt an **adaptive geometric rebind**
instead of refusing outright. It matches each stale `@face:*` reference to the
closest face in the regenerated topology by surface type, centroid, normal/axis,
radius, and area, then continues the solve only when every match is high
confidence. Ambiguous or low-confidence matches are still refused and reported;
the baseline package is never mutated.

**A face that MOVED is recovered from the words that chose it.** Stable face
ids survive a topology-*changing* edit, but not an edit that relocates the face:
`topology_identity` matches by exact geometry first, then by unique surface-type
and orientation, so a face that has moved among several look-alike planes gets a
fresh id — correctly, since guessing would be worse. Measured on the canonical
two-body bracket (AGENTS.md's own Engineering Mode example, where
`PLATE_THICKNESS` both dimensions the plate and *positions* the rib via
`rib.moved(Location((0, 0, PLATE_THICKNESS)))`): doubling it retired `face_012`
and the rib's top came back as `face_022`, so the recorded `@face:` pointer
resolved to nothing and `cae.generate_solver_input` refused with
`unbound_setup_faces`. The promised edit → re-solve → compare task could not
complete on a bracket, and the only documented recovery
(`ai_preprocessing.run_ai_preprocessing`) needs an Anthropic API key.

So `cae.setup_static` now records the phrase it resolved —
`target_selector: "rib_main top"` — beside the pointer it resolved it to, and
deck-time binding re-runs **the same deterministic resolver** when the recorded
face id is gone. This is not a looser matcher:

- `resolve_face_intent` refuses ambiguity, so a phrase that no longer picks
  exactly one face fails here exactly as it would have at authoring time;
- a package written before `target_selector` existed carries no evidence and
  keeps the old conservative refusal — the same discipline as `face_signatures`;
- a binding whose faces still resolve is left alone, so a rebind stays a real
  signal rather than routine noise;
- every recovery is reported in `rebound_from_selector` (id, selector, the new
  `face_id`, and the target it replaced). "The face your setup named is gone and
  another one is carrying the load now" is not something to apply quietly.

**A multi-face phrase recovers as a group.** `fix: "bolt holes"` becomes one BC
per hole, every entry carrying the same phrase — so recovering them one at a
time is impossible by construction: each asks "which single face is 'bolt
holes'?" and gets four. Measured in the part-family sweep, that refused the
whole promised task on a bolted mount plate, the most ordinary mechanical
fixture there is.

A group recovers when it is **interchangeable** — same kind, same DOFs, same
value — because then the physics is the union of the node sets and it does not
matter which entry takes which face. Face ids are not stable, so no per-entry
identity could be honoured anyway; a homogeneous group is exactly the case where
none is needed. Two things still refuse: a group whose **count** changed (four
holes becoming three is a different restraint, not a rebind), and a group whose
entries differ physically (guessing which hole restrained which DOF would be
inventing a boundary condition). Measured after the fix at a 3 mm mesh, the
bolted plate completes at **-80.1% displacement / -65.4% stress** for a doubled
plate thickness.

When only PART of a group retired (one hole moved, the other kept its id), the
entries still bound keep their faces and the retired ones take the free faces,
in id order. Handing them out by index over every recovered face could give a
retired entry a face another entry still held: two restraints on one hole, none
on the other. A group whose phrase now picks a single face is a change of
count and refuses too.

**The preflight says whether the rebind will work (`selector_rebind`).** When
face references are stale, `cae.prepare_solver_run` runs the deck-time
normalisation on a throwaway copy of the package and reports
`preflight.selector_rebind` (`recovers_all`, each `rebound` move,
`still_missing`). When it recovers every reference, the recommendation is the
ordinary `cae.generate_mesh` -> `cae.generate_solver_input` path, with a warning
naming each move. A cold-agent trial found the preflight recommending
`ai_preprocessing` (an API key) and a hand-written `cae_mapping.json` there,
while deck generation recovered every face on its own.

To recover:
1. A setup authored by `cae.setup_static` / `cae.apply_load_case`: regenerate
   the mesh and the deck; `selector_rebind` says beforehand whether that
   recovers every face.
2. For parametric variants / design-study candidates, enable adaptive rebind by
   calling the solver with `rebind_faces=True` and a `baseline_package_path`.
   `opt.sizing_sweep` and `solve_candidate_geometry` already do this.
3. Otherwise re-run `cae.setup_static` with the same words, or call
   `ai_preprocessing.run_ai_preprocessing` (needs an Anthropic API key; an
   experimental tool, listed only with `AIENG_MCP_EXPERIMENTAL_TOOLS=1`) with the
   same (or updated) task description.
4. Or use `cae.apply_setup_patch` to manually update `simulation/cae_mapping.json`
   (`face_ids` and `topology_hash`) and `simulation/setup.yaml`.
5. Then re-run `cae.prepare_solver_run` and `cae.run_solver`.

---

## Pointer syntax — `@kind:id`

Tool responses and `aieng.agent_context` output use pointer tokens to reference
geometry entities precisely. Use them verbatim in tool arguments and in messages
to the user — the UI renders them as clickable chips.

| Prefix | Refers to |
|--------|-----------|
| `@face:id` | A BREP face (loads / supports / fixtures) |
| `@feature:id` | A CAD feature (use in `cad.edit_parameter` featureId) |
| `@edge:id` | A BREP edge |
| `@group:id` | A named face group (load surface, constraint surface, …) |
| `@artifact:id` | A package artifact (step file, mesh, result file, …) |

Example: if `aieng.agent_context` reports `@face:f_top_001` as a flat surface
suitable for a fixed support, pass `"faceId": "f_top_001"` in your CAE setup call.

**Free-form faces and CAE.** Faces produced by the high-level helpers
(loft/sweep/sphere/spline) now keep the best available surface class
(`bspline`, `bezier`, `sphere`, `cone`, `torus`, `surface_of_revolution`,
`surface_of_extrusion`, or `freeform`) and carry `freeform: true`, `uv_bounds`
when available, and a *proxy* normal sampled at the face midpoint. That is
enough to pick them and bind a CAE boundary condition. The node mapping is
exact when exactly one mesh surface spans the face's bounding box
(`binding_method: "mesh_surface"`); otherwise it falls back to a tangent-plane
band around the proxy normal (`geometric_band`), which is approximate — read
`binding_methods` in the source-deck synthesis result. Planar faces remain the
safest fixture/load interfaces.

---

## Credibility tiering (read the `credibility` stamp)

Every result-bearing output carries a single **V&V-40 credibility stamp** under a
`credibility` key, derived from one shared classifier
([`aieng/src/aieng/converters/credibility.py`](aieng/src/aieng/converters/credibility.py)).
It consolidates the scattered honesty flags (`solver_executed`,
`is_solver_evidence`, `contact_physics_modeled`, `bolt_preload_modeled`,
`uncertainty_std`, `production_ready`) into one ordered tier so you don't
re-derive trust from a grab-bag of booleans. Tiers, **low → high credibility**:

`critique_finding` < `surrogate_prediction` < `proxy_assembly_result` < `executed_solver_result`

The stamp is `{tier, rank, label, evidence_basis, production_ready, signals, …}`.
The honesty invariant: a tier is **never more credible than its evidence** — an
output that claims `solver` but whose `solver_executed` is not `true` is
downgraded to `unverified` (rank 0) with a `downgrade_reason`. **Surface the tier
to the user** and never present a lower tier as if it were an executed-solver
result. `production_ready` is `false` unless explicitly certified — the workbench
does not certify by default.

**Running the solver is not the same as being right.** The invariant extends past
"did it run" to "could it have been right": a completed run whose mesh carries
`accuracy.band == "unreliable"` is also downgraded — in `classify_credibility`
(via `mesh_accuracy_band`) and in the result summary, whose `claim_tier` becomes
`unreliable_mesh` instead of `executed_solver_result`. This is enforced in code
rather than described in a report, because the failure it guards against is
exactly a real one: linear tets with ~1.7 elements through the thickness
returned **48% of the analytical root stress** — non-conservative — and were
stamped `executed_solver_result` with no warning. A `reliable` or `marginal`
band, or a package with no mesh metadata at all, leaves the tier untouched.

**A result solved before the edit is downgraded too (`geometry_stale`).** The
`stale_deck` guard refuses to *solve* a deck built for another geometry
revision, but a run that completed **before** an edit keeps its rank-4 stamp
afterwards while describing the old model. So each run's
`deck_provenance.json` revision is compared against the package's current one:
a mismatch downgrades to `unverified`, and the result summary's `claim_tier`
becomes `stale_geometry`. Read from that provenance and **not** from
`edit_impact.stale` — `cad.edit_parameter` sets that flag and only a CAD write
clears it, so the correct sequence (edit → re-mesh → new run's deck → solve)
leaves it standing, and a rule keyed on it would fire on every correct
re-solve. Which run is judged is the one `results/computed_metrics.json` names
as its source, else the only completed run; several completed runs with no
recorded source is **unattributable**, reported as unknown rather than guessed
by run-id order.

**An unjudged mesh QUALIFIES the claim; it does not downgrade it
(`mesh_accuracy_judged`).** `cae.generate_mesh` writes `band: null` with
`measured_on: "not_determined"` when it cannot judge accuracy at all — a hollow
or highly non-convex body, whose bounding box is the outer envelope and not a
wall, so there is no thickness to count elements through. That used to read
identically to "this package was meshed before accuracy existed", because both
are simply no band. It is now a separate signal, and it is deliberately **not**
a downgrade: `unverified` is rank 0, the same rank as "no solver ran", so
demoting an unjudged mesh would under-claim a real solve as hard as the original
defect over-claimed a bad one. Unknown is not known-bad. Instead the stamp
carries a `qualifications` list (and the result summary the same, beside an
unchanged `claim_tier`) saying the band is unknown rather than good, and to run
`cae.mesh_convergence` before relying on the number.

**An unconverged mesh study QUALIFIES the claim too (owner decision,
2026-10-27).** When the latest `analysis/mesh_convergence_report.json` says
`not_converged`, every stamp built from `read_solver_evidence` and the result
summary add a qualification naming the per-metric verdicts, beside an unchanged
tier. On the cold-agent bracket trial the stamp read `executed_solver_result`
with `qualifications: []` right after the study returned
`diverging_not_converged` / `oscillatory_not_converged`. It qualifies rather
than downgrades because that study scattered by ~6 % on stress and ~3 % on
displacement, and `unverified` would rank it with "no solver ran". The report
now records `geometry_revision`. A study of another revision is ignored, and one
that records none (written before this) qualifies with "does not record which
geometry revision it ran on".

**A producer must READ its evidence, not assert it.** The classifier can only
downgrade a claim its caller has not already decided. `analysis/cae_result_map.json`
passed `solver_executed=True` as a literal, so on that path the invariant was
unreachable: measured on the #368 cantilever, a package with its solver-run
evidence removed still stamped `executed_solver_result` while the result summary
— same package, same classifier — said `imported_computed_metrics`. Every
artifact carrying a `credibility` stamp derives its flags from
`cae_result_summary.read_solver_evidence(zf)` (completed `simulation/runs/*/solver_run.json`,
the mesh band and whether it was judged at all, and the geometry-revision
comparison). If you add another, use that reader; a stamp with no evidence behind
it downgrades to `unverified`, which is the honest answer. The field-descriptor
endpoint was the last stamp that did not: `GET /api/projects/{id}/fields/{name}`
stamped an FRD-backed field rank 4 with no mesh or geometry evidence, so the
same package could report `unreliable_mesh` in its summary and
"Executed-solver result" for the field it serves.

### The result states are separate questions — read the right one

"Does this project have results?" is four different questions, and collapsing
them is how an agent ends up citing a number nothing produced. Each has one
definition and one reader:

| Question | Field | Read from |
|---|---|---|
| Did a solver run finish? | `solver_executed` | `cae_result_summary.read_solver_evidence(zf)` — completed `simulation/runs/*/solver_run.json` |
| Does the package register result evidence that exists? | `cae.results_available` | `cae_result_summary.read_result_evidence(index)` |
| Were numbers actually extracted? | `cae.metrics_parsed` + `parsed_metric_names` | `cae_result_summary.read_parsed_metrics(doc)` — a metric whose `value` is `null` does **not** count |
| Which fields can be shown? | `cae.available_fields` / `artifact_detection.has_fields` | `cae_artifact_detector.field_names(members)` — the fields the package carries |
| Is a result-shaped artifact present at all? | `cae.artifact_detection.has_results` | `cae_artifact_detector` — member presence, not content |
| Do the results still apply to this geometry? | `edit_impact.stale` | `state/revalidation_status.json` |

**Each is tri-state where it can be.** `solver_executed`, `results_available`
and `metrics_parsed` are `None` when the package records nothing at all — which
is a different fact from `False` ("recorded, and there is none"). Do not
collapse them; 36 of the 44 packages on disk are in the `None` state.

`available_fields` used to be derived from design constraints that merely
*mention* "stress" or "displacement", so a project with targets and no solver
run reported `["stress"]`. It now reports the fields the package carries; the
target-side information is what `simulation_targets` and `constraints` in the
same payload are for. `has_fields` looked only for three `results/fields/*.vtu`
paths nothing writes — **False on all 44 packages**, including the 8 that carry
`results/fields/*.summary.json` and can serve two fields each.

These disagreed until #530. `results_available` was `False` on **all 8**
packages that have results, because the evidence index is written under
`entries` with `kind`, the reader looked for `evidence_items` with
`evidence_type`, and the schema requires a third spelling — so the field was
structurally unable to be true. `/engineering-action-plan`'s own `has_results`
(an endpoint since removed, #579) checked one pre-canonical member that exists
in **0 of 44**. The readers accept
every spelling rather than renaming one, because renaming fixes new packages
and silently redefines every existing one as having no results.

An entry with `exists: false` is a **placeholder** — the index lists evidence it
expects as well as evidence it has — so it is carried through as
`artifact_exists` but never counted as evidence.

---

## Tool taxonomy

**Experimental tools are not listed by default.** The design-study candidate
loop (`opt.propose_candidates` … `opt.write_report`, `opt.design_study_summary`,
`opt.topology_to_sizing`), assembly IR (`cad.define_part` / `define_interface` /
`define_mate`, `opt.run_assembly_topology_optimization`), engineering templates
and `ai_preprocessing.run_ai_preprocessing` stay registered — the REST routes,
UI panels and tools that call them internally still work — but an MCP client
lists them only with `AIENG_MCP_EXPERIMENTAL_TOOLS=1` (or `--experimental-tools`).
Every listed tool costs context in every session, and these are off the core
CAD → CAE loop; the full set is `EXPERIMENTAL_MCP_TOOLS` in
`aieng-ui/backend/app/mcp_tool_surface.py` (#579). `opt.sizing_sweep`,
`opt.doe_sizing_study` and single-part topology optimization stay listed.

### Onboarding / discovery (read-only)

| Tool | Purpose |
|------|---------|
| `aieng.agent_readme` | Compact operational quickstart by default; `detail: "full"` returns this complete guide, one `part` at a time |
| `aieng.guide` | Task-specific sections of this guide. `cad` / `cae` are the short contracts (and satisfy the gate); `cad-reference`, `cae-reference`, `cad-helpers`, `cad-modes`, `cae-assembly` hold the reference material they hand off via `see_also`; also `pointers`, `workflows`, `package`, `review`, … `full` is paged with `part` |
| `aieng.list_projects` | All known projects with id, name, status, and (for agent-built geometry) `named_parts` + `part_count` |
| `aieng.find_projects_by_part` | Locate a project by a part label (case-insensitive substring on `named_parts`) |
| `aieng.agent_context` | Compact context: pointers, stale warnings, next steps |
| `aieng.inspect_package` | Full project summary: geometry, CAE setup, results, verdict |

### Read-only inspection (no approval)

| Tool | Purpose |
|------|---------|
| `aieng.read_audit_log` | Recorded actions from the package's `audit_log.jsonl` (newest last, `limit` default 50), plus `audit_log_present` and a `coverage` line. **Only `cad.edit_parameter` appends to that log today**, so an absent or empty result means "no parametric edit was recorded", not "nothing happened" — geometry and solver history are traceable through `state/revalidation_status.json`, `simulation/runs/*/deck_provenance.json`, `solver_run.json` and `cae.compare_runs`. It used to read `<project_dir>/logs/*.json` instead — files written by the in-app chat / autopilot layer the MCP-first cutover **deleted** — so it returned nothing on every project built through today's path while the live trail went unread, and it ignored its own declared `limit` (always 8). Those leftover files are still listed under `recent_logs`, as file metadata rather than actions |
| `aieng.open_workbench` | Open the 3D workbench in the user's browser (`project_id` optional) when they ask to see the model. The MCP server serves it on `127.0.0.1` for as long as the session lasts, and later tool calls run through it, so the page follows the work. `open_browser: false` only returns the `url`. With `AIENG_BACKEND_URL` set and answering, it opens that backend instead. `code: workbench_not_installed` means the package was built without the interface; every other tool still works |
| `aieng.recent_activity` | Recent CAD build/activity events + iteration errors for a project (paginated by `limit` / `since_ts`) — headless build feedback without the web viewer. Poll with `since_ts=latest_ts` for new events |
| `aieng.validate` | Schema + rule validation report (no mutation) |
| `aieng.write_completeness_report` | What is missing before simulation |
| `cae.prepare_solver_run` | Solver preflight — checks readiness, runs nothing. Returns `recommended_next_calls` with tool/input/reason entries for missing artifacts and stale face references |
| `cad.get_source` | Accumulated build123d source + `{named_parts, has_base}` — call before an incremental edit |
| `cad.list_editable_parameters` | List the parameters editable fast via `cad.edit_parameter` (the "point" of point-and-shoot): per-parameter `featureId`/`parameterName` (over MCP each constant is listed once, with the other parts it sets in `also_sets`; `response_detail: "full"` lists every feature) + `cad_parameter_name`/current/min-max + `scope` (`local`/`global`/`unscoped`) + a summary. `scope` is re-checked against the CURRENT source, so a stored `local` that actually ripples is corrected to `global` with a `scope_note`. Answers "what can I change here?" |
| `cad.validate_subpart` | Execute a build123d **fragment** in isolation (no package write, no project mutation) and report whether it builds into a usable solid — build success or the exact error, non-empty-solid check, solid/face counts, per-part + total volume/area, union bbox. Verify a sub-structure (sketch→solid, a boolean, one sub-assembly) **before** committing it. `valid` = builds into a non-empty solid, NOT a manifold/watertight guarantee |
| `cad.validate_targets` | Deterministic geometry **target validator**: pass a list of targets (`named_part_present`, `feature_present`, `part_count`, `overall_size`, `part_size`, `part_center`, `no_floating_parts`, `no_deep_overlap`) and get pass/fail/unknown per target with measured-vs-expected. If no `targets` are passed, auto-loads the CAD brief's `validation_targets`. Verifies the brief's exact promises — catches plausible-but-mispositioned / over-modeled builds. Bbox-level, not GD&T; read-only |
| `cad.author_brief` | Author the **pre-code CAD brief** + validation-target list (units, model_type, parts, key dimensions) BEFORE `cad.execute_build123d`. Stored as a project sidecar; auto-derives `validation_targets` that `cad.validate_targets` checks the built model against — the plan→build→verify loop. Planning artifact only (no approval, no geometry) |
| `cad.get_brief` | Read-only: return the project's authored CAD brief (or `not_found`) |
| `cad.diagnose` | Read-only **diagnostic snapshot + repair verdict**: composes `cad.design_review` (critique + symmetry + fidelity + fix targets), structural checks (no floating / deep overlap), and the brief's `validation_targets` into one snapshot with risk `triggers`, a `ready` / `needs_repair` `verdict`, and prioritized `repair_actions`. Repair-loop contract: for a high-risk build, fix every blocking issue and re-diagnose until `ready` before presenting. `fits_onto` (a project_id or a part name) also checks the part against the one it mounts on, in their stored positions: contact and gap, overlap above 0.1 mm³, and whether each full round hole meets a hole or pin; the project's own id means the STEP imported there. Mutates nothing |
| `cad.critique` | Deterministic engineering audit with process-aware DfM rule packs (`cnc`, `sheet_metal`, `casting`, `fdm`, `sla`, `metal_print`). Checks min wall, standard hole sizes (CNC/sheet_metal only), floating components, and missing mounting interfaces. Also returns a separate **`fidelity`** block (modeling quality: `designed`/`basic`/`crude` + score) flagging primitive-stacking, no edge-breaking, bare boxes, and hidden parts. Each finding cites the rule pack/thresholds. Read-only. |
| `cad.design_review` | Read-only self-review: `cad.critique` + the left/right **symmetry** checks critique lacks + a concrete `cad.edit_parameter` **fix target** (featureId/parameterName/range) bound to each fixable finding, **plus the modeling-`fidelity`** verdict (separate axis from DfM — a crude-but-manufacturable part is flagged so you don't present it as done). Returns a severity-ranked `actions` list + merged verdict. Changes nothing; fixes still go through approval. Use it to self-correct before presenting a result |
| `cad.list_snapshots` | List the recent CAD undo timeline. A snapshot is recorded automatically after each successful `execute_build123d`/`edit_parameter`/`replace_part`/`remove_part`. Returns tiny metadata only (`snapshot_id`, `created_at`, `tool_name`, `part_count`, `named_parts`) — pair with `cad.restore_snapshot` |

### Geometry creation (requires approved modeling plan — mutates package)

| Tool | Purpose |
|------|---------|
| `cad.execute_build123d` | Run caller-supplied build123d code to create/replace geometry (mode=replace\|append). Optional `name` sets a human-recognizable project name (else placeholder projects are auto-named from part labels); optional `model_kind` (auto\|organic\|mechanical) gates the feature-graph heuristics |
| `cad.edit_parameter` | Fast parametric edit: replaces a named constant in `source.py` + re-executes build123d (no LLM). Requires the feature to carry editable parameters — see "Parametric editing" below |
| `cad.replace_part` | Swap ONE named part (by `.label`) for caller-supplied build123d code, keeping everything else. Re-executes, no LLM. See "Part-level edits" below |
| `cad.remove_part` | Drop ONE named part (by `.label`) from the model. Re-executes, no LLM |
| `cad.set_reference_image` | Attach a reference photo/drawing to a project so future thumbnails include it side-by-side for proportion calibration |
| `cad.search_reference_image` | Search Wikimedia Commons for `query` and auto-attach the best match via `cad.set_reference_image` — use when the user names a real target but gives no picture. Returns `page_url` for source/license verification; `no_results` degrades gracefully. No approval (same as `set_reference_image`) |
| `cad.generate_drawing` | Workshop drawing of the current geometry as PDF and DXF in `<project>/drawings/`: three views, overall and step dimensions, hole callouts with positions, title block (`title`, `drawing_number`, `revision`, `drawn_by`, `general_tolerance`, `material`, `sheet`, `projection`). Model a threaded hole at its tap drill size and name it in `threads: [{hole_diameter_mm: 6.8, thread: "M8"}]`; the callout then reads `4x M8, DRILL Ø6.8 THRU`. Pass on the fits the user states in `fits: [{diameter_mm: 25, tolerance: "k5"}]`: every shaft of that diameter then reads `Ø25 k5`. Hole classes are capitals (`H7`), shaft classes small letters; a diameter the part does not have is refused. Roughness and deburring go in `notes: ["Raised face Ra 3.2"]`, printed above the title block. Holes evenly spaced round a round part or another hole read `4x Ø18 THRU ON Ø125 BOLT CIRCLE`. The limits in mm of ISO 286 classes up to 500 mm are printed above the title block. V-groove callouts show angle, pitch, width and first position. Equally spaced parts show pitch. Hidden edges are left out where a visible edge covers them. `inspection: true` (one part) puts a number in a circle on every size and writes `<name>-inspection.xlsx` with the same numbers: nominal, limits from `fits` and `general_tolerance` (ISO 2768-1 or `±0.1`), a blank for the reading, and OK / NOT OK worked out by Excel for every size and the whole piece; `inspection: 5` gives five pieces a column each; with `hole_table` the hole names are the numbers. Sizes without limits are in `inspection.without_limits`. `assembly_steps: [{parts: ["cover"], text: "Put the cover on"}]` writes assembly instructions as `assembly.pdf` instead: the parts list, then a picture for each step with the new parts in blue, pulled out the way they go in. Put the parts in the order they are fitted and write `text` in the worker's language. `bolt` means all of `bolt_1` … `bolt_4`; `from: "+X"` sets the side a part comes from. Pass on the `warnings`: a part that finds no free way in usually means a wrong order. `exploded: true` writes one page as `exploded.pdf` instead: all parts pulled apart in the order they come off, with item numbers and the parts list, for a manual or a spare parts sheet. For an assembly or a weldment `parts_list: true` adds the parts table of `generate_bom` and its item numbers on the picture; then the views give where each part starts and ends. Parts that nobody can see in the picture are named in `warnings`. `hole_table: "lower_left"` (or another corner, as each view shows it) numbers the holes and lists their X and Y from that corner on the sheet and in a CSV; signs follow X right, Y up. `part: "jig_body"` draws one part of an assembly alone, square to the views, with its quantity; such drawings do not follow later edits, and the edit says so. A slot or keyway reads `SLOT 12 N9 x 45` (`fits` with the width as `diameter_mm`), a keyed bore `Ø30 H7 THRU, KEYWAY 8 JS9, 33.3 OVER BORE`, and a stepped bore lists its diameters in order, `FROM THIS SIDE: Ø52 H7 x 15, Ø40 x 30`. A hole that opens on the other side of its view reads `FROM FAR SIDE`. A `±` or `+0.14/0` tolerance in `fits` also goes on a length between flat steps or hole centres (`{diameter_mm: 59.88, tolerance: "±0.04"}`, with `axis: "X"` when several axes have it; without `tolerance` it is a plain dimension, such as the distance of two holes); equal grooves read `2x 1.3 +0.14/0`, lengths that follow from toleranced ones are left out, and `toleranced_lengths` says where each one sits, so check it. An assembly with many bores and no `parts_list` gets an outline drawing: overall sizes and the holes seen from outside, with a further view from the opposite side when that side has holes of its own (`extra_view`). `welds: [{throat_mm: 3}, {throat_mm: 4, parts: ["foot"]}, {throat_mm: 0, parts: ["cover"]}]` turns a weldment into a weld drawing with the parts table: an ISO 2553 symbol for each kind of joint, its length, and the length in all. One part means all its joints, several mean the joints between them, 0 means not welded. The most exact entry holds for a joint, then the last. Only joints on flat faces are measured; the others are named in `warnings`. A bent sheet also gets its flat pattern with every bend named; `k_factor` is that of the workshop, the same as for `target: "flat"`, and sizes then run to the outside of the sheet. `output_path` (the user's full path, `.pdf`) puts all files there; after a correction use the same path again: a file that the workbench wrote and nobody changed is replaced and named in `replaced_our_earlier_version`. Chamfers and shoulder fillets round the outside of a turned part are called out where its length is seen (`2x 1 x 45°`, `2x R1`), and so are the diameters of a stepped shaft. Dimensions are real DXF DIMENSION entities at true size. After any tool that changes the model, an existing drawing is redrawn with the same options and the result carries `drawing: {status: "updated" \| "out_of_date"}`; the REST downloads (`/drawing.pdf`, `/drawing.dxf`) never serve an outdated sheet. What the views cannot dimension is listed in `not_dimensioned` and on the sheet. `section: "front"` (or `"top"`, `"side"`) replaces the picture by a hatched cut A-A seen like that view, through the largest bores or at a given place (`"front 12.5"`, mm on the model axis); use it for stepped bores, pockets and passages. No GD&T; a person checks it before it goes to a workshop |
| `cad.undo` | Undo the latest CAD edit (`expected_revision_id` from `aieng.agent_context`), or reapply it with `redo: true`. One step. Returns `change` and `unbound` (loads and supports whose faces are gone). Solver runs are kept and marked stale |
| `cad.export_step` | Write the current geometry as STEP into `<project>/exports/`, or as STL in mm for 3D printing with one file per named part (`output_path` ending in `.stl`). `part: "clamp_base"` writes that part of an assembly alone. Give the full path when the user named a folder: the file is placed there too, and for a part built from scratch later drawings and handoffs follow it. An existing file is refused unless `overwrite: true`, which needs the user's permission. For a project imported from a file on disk, this tool, `cad.generate_drawing` and `aieng.export_handoff` also place a copy beside that file and return it as `user_files`: name that path to the user. Copies never replace a file and do not follow later edits |
| `aieng.export_handoff` | Files for another program in a new folder under `<project>/exports/`: `target: cad` gives the STEP; `abaqus`, `ansys` and `nastran` add the solved mesh, material, supports and loads (static or modal). `README.md` there lists units, the size, volume and results to compare after the import, and what does not travel. Every file is read back first: a difference exports nothing (`handoff_check_failed`), and a run of older geometry or an older setup is refused. The check covers the file, not the other program: `opened_in_target` is always `false`, so never say it was tested there |
| `aieng.convert_file` | Rewrite an Abaqus, CalculiX, Nastran or Ansys file for another of these programs, without a project, remesh or solve. Linear static and modal files with solid elements. Writes `<name>-for-<target>/` beside the source with the file and a `README.md` that lists what was carried over. Target `step` turns a SOLIDWORKS, Inventor, NX, CATIA V5, Fusion, FreeCAD or (often refused) Creo part into STEP with cadmpeg, an optional separate program (`cadmpeg_missing` says how to get it). The result must hold closed, valid solids that match the shape SOLIDWORKS and CATIA store in their files; otherwise nothing is written (`not_usable`). Solids with a small gap or overlap are named. Bonded parts (`*TIE`, bonded Ansys contact, `MPC`, `*EQUATION`) are written as equations between nodes; other contact is named. Content it cannot carry stops it (`needs_user_input`, `not_read`); pass the list as `accept_not_read` only after the user agreed. The written file is read back and compared first. `warnings` name pieces of the mesh that touch without being connected, and pieces without a support. `opened_in_target` is always `false`. Target `flat` unfolds a bent sheet (one STEP solid or native part) into a DXF with the layers CUT, BEND_UP and BEND_DOWN; a part that is not one sheet of one thickness is refused (`not_a_sheet`). Its size depends on the workshop's `k_factor` (default 0.5, named in `warnings`). `sheet` holds what a quote needs: flat size, thickness, bends, `cut_length_mm`, `pierces` and `weight_kg` for steel, stainless steel and aluminium |
| `aieng.compare_files` | What changed between two versions of a part, without a project. Reads STEP and the native CAD parts that `aieng.convert_file` reads. Returns the changes in drawing words (`4 × Hole Ø 6.6 → 8 mm`) with the box each one lies in, the overall figures that differ, and `cautions` (inches read as millimetres, unrelated parts, volumes that differ without a changed surface). Shape only: no names, colours, materials or tolerances. A move gives its shift in x, y and z (`by_mm`). `comparison` opens the coloured 3D view through `aieng.open_workbench`. `output_path` (.pdf or .html) saves the list as a page to forward |
| `cad.restore_snapshot` | Roll the CAD back to an earlier snapshot (`snapshot_id` from `cad.list_snapshots`) and republish the viewer. The current state is snapshotted first; solver runs are kept and marked stale. For the latest edit use `cad.undo` |

### Materials & standard parts (read-only)

| Tool | Purpose |
|------|---------|
| `list_materials` | List available engineering materials, optionally filtered by `category` or `query` |
| `get_material_details` | Return full properties (mechanical, thermal) for a specific material |
| `compare_materials` | Compare two or more materials side-by-side with normalized scores |
| `list_standard_parts` | List available standard part types (fasteners, bearings, shafts, profiles, holes) |
| `get_standard_part_specs` | Return Shape IR spec, editable parameters, and presets for a part type |
| `insert_standard_part` | Insert a standard part into a **Shape IR** project (preset + optional overrides). A project built with `cad.execute_build123d` has no Shape IR and is refused: use the standard parts in `cad-helpers` |
| `generate_bom` | Generate a Bill of Materials from the project's feature graph. `folder` (full path, no project needed) lists every STEP file below a folder instead: size, bodies, volume, weight with `material`, and which files hold the same shape, also if it is turned; mirror images count as the same and a warning says so. `output_path` (`.xlsx` or `.csv`, a filename or the user's full path) saves it; `extra_items` adds bought parts that are not modelled, such as screws. Named parts that differ only in their number (`leg_1` to `leg_4`) and have equal size, volume and material are one line with a quantity. The bodies of an imported assembly are its parts, each with size and volume; `material` applies to parts without one and gives the weights; a material that is not in the library takes its density with the name (`NBR 1300 kg/m3`). `centre_of_mass_mm` is that of the modelled parts in model coordinates, for lifting points and supports. A straight bar with two flat ends (tube, flat, angle, round) also gets its saw data: profile, `cut_length_mm` from tip to tip, end angles off a square cut, and the short side of a mitred frame bar; bars cut alike are one line under any name |

**Usage examples:**
```
# Query materials
list_materials { category: "Aluminum Alloy" }
get_material_details { material_name: "Al6061-T6" }
compare_materials { material_names: ["Al6061-T6", "Steel-316L"] }

# Query and insert standard parts
list_standard_parts { category: "fastener" }
get_standard_part_specs { part_type: "hex_bolt", preset_name: "M8" }
insert_standard_part { part_type: "hex_bolt", preset_name: "M8", position: [0,0,0] }

# Generate BOM
generate_bom { format: "markdown" }
```

Before an incremental edit, call **`cad.get_source`** (read-only) to see the current
accumulated script, which named parts already exist, and whether `has_base` (append
is possible).

### CAE setup (no approval)

| Tool | Purpose |
|------|---------|
| `cae.author_load_case` | Record the load case as a **requirement** — same engineering words plus acceptance criteria. Resolved against the geometry at authoring time; criteria land in `task/design_targets.yaml` |
| `cae.apply_load_case` | Materialise a recorded load case into the CAE setup — the requirement becomes the analysis |
| `cae.setup_static` | Author a complete static setup from ONE engineering-language call — material + where it is held + where the load acts. Resolves ordinary words to real faces, writes every artifact in the right shape, echoes back what it bound |
| `cae.apply_setup_patch` | Patch CAE setup artifacts (materials, BCs, mesh params) — the low-level path for what `setup_static` does not cover |
| `cae.generate_mesh` | Mesh the current geometry with gmsh → `simulation/mesh/mesh.inp` + `mesh_metadata.json`. **Second-order tets (C3D10) by default** — read the `accuracy` block before quoting a stress. Records the geometry revision it was built for, so a deck cannot later be generated on a mesh from before an edit (`code: "stale_mesh"`). Was documented only in the workflows and the accuracy prose, never in a tool table — a cold-start agent trial noted it would have skipped meshing entirely had it planned from the tables |
| `cae.generate_solver_input` | Generate CalculiX `.inp` deck from setup artifacts. Refuses `stale_mesh` when the mesh predates the current geometry |
| `cae.mesh_convergence` | **[APPROVAL]** Solve the same setup at several mesh sizes and report GCI / apparent order / a converged verdict per metric — the real answer to "is this stress trustworthy", which the `accuracy` band only estimates. Runs on the CURRENT geometry only |
| `report.generate` | Self-contained HTML engineering report, **written to `<project>/reports/engineering_report_<UTC>.html`** and returned as `report_path` plus a `summary` (claim tier, qualifications, setup, mesh, convergence verdict, yield margin, key results); `include_html: true` also returns it inline as `html`; `format: "pdf"` also writes a PDF (`pdf_path`), printed by the Chrome, Edge or Chromium on the machine — with none, the HTML is still written and a warning says so. `output_path` (.pdf or .html) also puts the report where the user wants it (`user_files`); an existing file is kept and the next free name used. `output_path` ending in `.xlsx` writes `calculation` alone as an Excel sheet: one row per line, Markdown tables with lines, plain numbers as numbers. A table cell such as `=[Machine rate]*[@Time]/60` calculates in Excel: `[row]` is the first number of that row, `[row][column]` one cell, `[@column]` the cell of its own row and `SUM([column])` the numbers above; `calculated` returns the results, so quote those. A number that shares its cell with text or a unit cannot be used. Use it for a quotation, a bend table or any other table that no tool writes. A line `[picture]` in `calculation` shows the model there at full width instead of small at the top. `calculation` (Markdown) prints a hand calculation, such as a weld or a key, as its own section, marked as not checked by the program. It needs no geometry: an empty project gives a page with the calculation alone. Each overlap that `cad_review` finds with `no_interference` is drawn in red, with its two parts, volume and place. It never writes into the `.aieng` package. Inline-by-default ran to ~60 KB, over Claude Code's MCP output cap, so an agent could not read the report it had just produced. The first page is for a reader outside the project: a one-sentence answer, material, loads, supports, peak stress, margin, what to know before using the numbers, and the stress picture (`app/report_summary.py`). It withholds numbers from a stale, mislinked or `unreliable_mesh` result. The PDF ends after the pictures and checks; the **claim tier** and the technical sections named next sit in the HTML's "Full record", which is not printed. "Analysis Setup and Result Quality" states the bound loads/supports, the mesh and its accuracy band, the convergence verdict, where each peak sits (and the setup entity it is near), and yield / peak nodal von Mises — read from the package, not recomputed. "Stress Result" is a von Mises contour of the run the metrics came from, drawn on the mesh that run solved (from its own deck and FRD), with the peak marked; `stress_figure_embedded` says whether one was drawn. Also includes the "Design Change (Before / After)" section. The BOM lists named parts only (a hole pattern is a feature of a part), with material from the CAE setup marked as such when the part records none |
| `cae.write_mesh_handoff` | Write mesh handoff contract for external Gmsh |
| `cae.import_solver_evidence` | Import an external solver result file as evidence |

### Simulation execution (requires approval — runs external CalculiX)

| Tool | Purpose |
|------|---------|
| `cae.run_solver` | Execute CalculiX on the generated input deck |
| `cae.analyze_step` | STEP in, verdict out: create a project, import a `.step`, `cae.setup_static` in engineering words, then `cae.run_simulation_pipeline` — one call. Each step keeps its own refusals; a refusal after the project is created returns with the `project_id` (an unreadable `step_path` is refused before). A STEP that yields no real B-Rep topology is refused (`no_real_topology`) rather than set up on placeholder faces |

### Post-processing (no approval)

| Tool | Purpose |
|------|---------|
| `cae.extract_solver_results` | Parse CalculiX FRD → `computed_metrics.json` |
| `cae.compare_runs` | Read-only **before/after** of two runs in one package: each side's metrics re-derived from **that run's own FRD** (not the shared `computed_metrics.json`, which holds only the latest extraction), reported beside the geometry revision its deck was built for. Defaults to the oldest and newest runs that have a result; a named run with no result is refused, never replaced by another run's. Runs nothing, writes nothing |
| `cae.extract_field_regions` | Cluster high-stress / high-displacement regions |
| `cae.map_results` | Map stress/deflection results back to topology entities, object_registry objects, and `source_ir_node` → `analysis/cae_result_map.json` (unmapped regions reported honestly) |
| `cad.tolerance_stackup` | Read-only 1D tolerance stack-up: pass an ordered list of contributors (name, nominal, plus, minus, optional distribution) and get worst-case arithmetic min/max, RSS sigma and confidence-band min/max, controlling contributors, and honesty notes. Assumes independence and +/- 3-sigma tolerance coverage; not a GD&T solver. No geometry mutation. |
| `opt.sizing_sweep` | Parametric sizing sweep (approval required): vary ONE editable dimension across explicit `values` OR a `{min, max, steps/step}` range, solve each variant with real static FEA, and rank by objective. Range values are clamped to the parameter's declared min/max and the report says so (`range.clamped`, `range.requested`); a range entirely outside the bounds is refused. Each variant carries the mesh `accuracy` band; a variant that passes the constraints only on an `unreliable` mesh gets status `unreliable_mesh` and is never recommended. The report's `boundary_estimate` interpolates (log-log) where the active constraint is met between the winner and its infeasible neighbour — an estimate, not a solve; `refine_boundary=true` spends one extra solve there and that variant wins only if it solves feasible. When the winner's stress peak sits at a sharp corner, a fully fixed face or a point load, `warnings` says so; `verify_convergence=true` re-solves the winner on a finer mesh. Default is recommend-only; `apply_winner=true` applies a `safe_to_apply` winner through the audited `cad.edit_parameter` path and reports its `regression_diff`. A variant that fails to solve is reported honestly and never recommended. |
| `opt.doe_sizing_study` | Multi-parameter DOE sizing study (approval required): jointly vary 2+ editable parameters, generate a full-factorial design (explicit values or stepped ranges) or a true Latin hypercube (`lhs`: `budget` points over each `range {min,max}`, one per stratum, seeded — the seed is reported) within a 64-point budget, solve each design point with real static FEA, and rank by objective + constraints with the same mesh-band rule as the sweep. Baseline never modified; failed points reported honestly. |
| `opt.derive_problem_from_cae` | Derive a topology-optimization problem (grid + supports + loads + design space) from a project's CAE setup + geometry (`topology_map` faces + design-space bbox). Reads the setup **whichever path authored it** — `simulation/setup.yaml` or the key-free `simulation/cae_imports/parsed_*.json`, and in either an `@face:` pointer target, an NSET name, or a `target_feature`. Read-only; returns the problem + a `derivation` block. `dimension=2d` (default) projects supports/loads onto the plane of the two largest dims; `dimension=3d` keeps the full 3D layout (structured voxel grid, supports→boundary layers, full 3D force). **Both dimensions return `status=needs_user_input` rather than substituting a preset** when the BCs can't be mapped |
| `opt.run_topology_optimization` | Run topology optimization (built-in self-contained SIMP, compliance-min, sparse numpy/scipy — no external solver; result reports `converged` / `final_change` / `non_discreteness_percent`) → `analysis/topology_optimization.json`. `simp_2d` (default) or `simp_3d` (experimental structured-voxel 3D, `dimension=3d`; honest `capability` block: experimental_reference, production_ready:false). Honest coarse limitations recorded. Set `auto_derive` (or omit `problem`) to derive supports/loads/design-space from the project's CAE setup; either dimension may return `needs_user_input` instead of guessing |
| `opt.writeback_to_shape_ir` | Author the optimization result back into `geometry/shape_ir.json`, then recompile through runtime routing → the optimized body meshes/views + gets verification + object_registry, linked to its `design_space_node`. 2D: `method=contour` (default) writes a marching-squares boundary as an `extruded_region` (`boundary=spline` default → closed periodic spline / CAD-friendly curve, falls back to `polygon` if it would overshoot the design-space envelope); `method=voxels` writes the blocky `density_voxels`. 3D: `method=surface` (default) writes a smooth **marching-cubes** `surface_mesh` proxy (mesh / lossy / not production CAD; falls back to `voxels` if no isosurface); `method=voxels` writes the blocky 3D `density_voxels`. Placed in the design-space frame. Default representation `brep_build123d` for 2D (analytic faces — pickable, STEP-exportable; auto-falls back to `manifold_mesh` if the B-Rep build fails); 3D defaults to `manifold_mesh` |
| `postprocess.generate_computed_metrics` | Import metrics from CSV/JSON |
| `postprocess.refresh_cae_summary` | Regenerate result summary + evidence markdown |

**Both batch solves bind `cae.setup_static` targets.** `solve_package_static`
(the solver behind the sweep, the DOE study, `cae.mesh_convergence` and the
candidate solver) now runs `normalize_cae_bindings`, the same step that deck
generation runs, on a throwaway copy. Before this, a `@face:` target with no
`cae_mapping.json` reached CalculiX as `*CLOAD` on an undefined set: measured on
a 100 x 20 mm cantilever, 5 of 5 sweep variants and 12 of 12 DOE points aborted
with code 201, and the sweep blamed the mesh. `mass` is solid volume (mm³), or kg
when `density` (positive, kg/m³) is given; the DOE used to read a `volume_mm3`
metric no solver writes, so its default `min_mass` objective could never
recommend. Verified against Euler-Bernoulli beam theory in
`aieng-ui/backend/tests/test_sizing_cantilever_vv.py`.

**A solve that does not fit in memory is not started.** Before every CalculiX
launch the free memory is compared with an estimate from the node count. Too
little returns `code: "not_enough_memory"` (batch solves: a `SolverMemoryError`
on that variant) with a mesh size that should fit. Solves estimated under 4 GB
always run. The estimate is for static solves and on the lower side.

**A silent CalculiX crash is not a mesh verdict.** ccx 2.23 on Windows
intermittently exits with 0xFFFFFFFF (0xC0000090 when started without conda, seen
with 2.24) after printing its size estimates — no
`*ERROR`, no FRD — and the same deck solves on a re-run (measured: about one
run of the cantilever V&V in three). The batch solve therefore re-runs the same
deck when CalculiX produced no result and reported no error (up to four times for
those two codes, because the crash comes in bursts; once otherwise), and labels the
variant `solver_retry`; a run in which CalculiX reports an error is never
retried. A crash that survives the retries is reported `likely_cause:
"solver_crash"` with a same-mesh retry, not a finer mesh. A REPORTED error is
classified by what it says: `mesh` (finer-mesh suggestion) only when ccx names
the mesh — jacobian, distorted elements, negative volume, inconsistent
orientation; `solver_internal_limit` for ccx's own array sizing
(`*ERROR in bounadd: increase nboun_`, seen on retries of the silent crash,
#549); otherwise `solver_error`, pointing at `solver_diagnosis` without a guess.

**A refusal is not a problem — do not pass it back.** The derivation returns
`status: needs_user_input` rather than inventing supports and loads, and the
next documented step is "inspect this, then pass it to
`opt.run_topology_optimization`". Passing a refusal verbatim used to return
`status: ok`: with no usable explicit BCs the optimizer substitutes the textbook
**cantilever preset**, so a plate with no supports and no loads produced a full
density field, `warnings: []`, and an `analysis/topology_optimization.json` that
`opt.writeback_to_shape_ir` would turn into the part's geometry. Both the tool
and `run_topology_optimization` itself now refuse it (`code:
"problem_refused"`), carrying the derivation's reason forward. Ask for a preset
problem explicitly (`bcs: {preset: "cantilever"}`) if that is what you want.

The solver layer agrees: explicit `bcs.supports` / `bcs.loads` that cannot carry
a load (no support, no load, zero force, or every loaded node also clamped) raise
the same `problem_refused` instead of silently becoming the cantilever preset —
reachable before by merging `problem: {bcs: {loads: []}}` over a derived problem.
A problem with no BCs at all still solves the default preset, with a warning that
says so.

**Read `converged` before using a layout.** `simp_2d` / `simp_3d` are sparse,
vectorized SIMP in the style of Andreassen et al. (2011) "top88" (modified SIMP,
`Emin=1e-9`; sensitivity filter default, `filter: "density"` optional). On top88's
own half-MBB benchmark (60x20, volfrac 0.5, penal 3, rmin 1.5) they reproduce a
line-by-line port of `top88.m` iteration by iteration (94 iterations, c=203.19).
That benchmark needs 94 iterations; the old cap of 40 stopped it less than halfway
and reported the result like a finished one. The cap is now 200, and every result
carries `converged`, `final_change`, `max_iters_reached` and
`non_discreteness_percent` (Sigmund 2007 M_nd; 0 % = black/white). A non-converged
run also adds a `NOT converged` warning. Measured scale: a converged 300x100 2D run
(rmin 7.5) takes ~30 s; 3D (direct sparse solve) ~3000 voxels takes ~40 s.

**`cae.setup_static` writes pointer targets, and the derivation reads them.**
The one-call authoring path records each BC and load as
`target: "@face:face_001"` — which the deck path resolves and which AGENTS.md
calls "not a missing mapping". The setup reader knew only `target_feature` and
NSET names, so it dropped every BC and load, and the derivation honestly
reported "0 support(s) and 0 load(s)" for a perfectly good setup: the whole
topology-optimization chain was unreachable from the workbench's own CAE
authoring path, in 2D and 3D, with any design space. A target that still
resolves to nothing is now recorded in the synthesized setup's
`unresolved_targets` instead of vanishing.

**A 2D problem it cannot honestly pose is refused, not replaced.** The 2D
projection plane is spanned by the design space's two **largest** dimensions, so
for a plate or bracket the load that matters — bending, normal to the face — is
always along the thinnest axis and has no in-plane component. Re-picking the
plane does not rescue it: a plane containing that load is only as tall as the
part is thick (a 6 mm plate on a 48-cell grid gives 2 cells). Plane-stress
simply cannot carry plate bending, so the derivation returns
`status: needs_user_input` naming that, and points at `dimension="3d"`.

It used to return `status: "ok"` carrying the **`cantilever` preset** instead —
measured on a dogfood motor mount, a real 500 N bracket was posed as a textbook
beam, and `opt.writeback_to_shape_ir` would have written that result back as the
part's geometry. The 3D derivation in the same module already refused this way;
now both do.

**Know what the design space is, and name another when you need to.** It
defaults to the **largest single solid**, so on a two-body bracket
(`base_plate` + `rib_main`) a load applied to the rib lies outside it. The
derivation refuses, names the owning part, and lists what you could pass
instead:

```yaml
status: needs_user_input
diagnostics: load 'load_001' face face_020 (on rib_main) lies outside the design
             space 'base_plate'. Name another with design_space_node —
             e.g. whole_model for the envelope spanning every body.
design_space_candidates: base_plate (solid) | rib_main (solid) | whole_model (model_envelope)
```

Pass `design_space_node` to `opt.derive_problem_from_cae` or
`opt.run_topology_optimization` — a body name, or **`whole_model`** for the
envelope spanning every body. Measured on that bracket: the default refuses,
`whole_model` derives a 16×11×4 problem (1 support, 500 N on 15 cells) and the
optimizer takes compliance from 7.5e4 to 9.4e3 at the target volume fraction.
The default is deliberately unchanged — which body is the design space is an
engineering decision, not something to infer.

**A load may act on a face that cuts through the design space.** A boundary
plane is not required: a bracket's load enters through the rib's *inclined*
face, which spans the domain rather than bounding it. Such a load maps to the
voxels the face occupies and the derivation records `mapping: "occupied_cells"`
plus a warning saying so; an ordinary boundary face stays `"boundary_layer"`.
Supports remain boundary-only — a support in mid-domain is a modelling error far
more often than an intent.

Face normals come from the topology's recorded `normal`, not from the bounding
box's thinnest extent: a gusset hypotenuse is thin along the rib's *thickness*,
so the bbox heuristic read a 32°-inclined load face as a y-normal face sitting
mid-model, and no choice of design space could rescue it.
**Mesh-to-CAD reconstruction honesty.** Mesh outputs may run a conservative
backend-only reconstruction ladder after region segmentation / analytic fitting:
face candidates → OCC face validation → stitching plan → OCC sewing →
closed-shell solidification → STEP export → roundtrip verification. STEP export is
allowed only when OCC validates a real closed shell and solid; partial shells write
diagnostics (`diagnostics/mesh_brep_sewing.json`,
`diagnostics/mesh_brep_step_export.json`,
`diagnostics/mesh_brep_roundtrip_verification.json`) but no STEP. Successful
reconstruction writes derived CAD only to `geometry/reconstructed.step` and never
overwrites the source/generated STEP. When reconstructed topology replaces
`geometry/topology_map.json`, the original mesh topology is preserved at
`geometry/mesh_topology_map.json`; failed reruns remove stale reconstructed artifacts
and restore mesh topology. Reconstructed STEP (`geometry/reconstructed.step`) is
mesh-derived/lossy, not original design history, not production CAD certification,
and freeform/NURBS fitting remains future work.

### Package lifecycle

| Tool | Purpose |
|------|---------|
| `aieng.create_project` | **Create an empty project** and return its `project_id` — the first call when nothing exists yet. Every other tool takes that id. It was absent from AGENTS.md, README.md and the prompt guide: a cold-start agent trial found it only by reading the raw MCP tool list, and the documented flow began at `aieng.list_projects` while silently assuming a project already existed |
| `aieng.convert` | Import STEP, IGES, BREP, FreeCAD or Shape IR into a `.aieng` package. The answer of a STEP import carries a picture of the model in four views, each body in its own colour: look at it before you judge what the part is. IGES, BREP and FreeCAD files are read without that program and turned into STEP first; `converted_from` reports solids, size and volume, so compare them with what the user expects. A file that does not give clear closed solids is refused with the way out. Native SolidWorks, Inventor, NX, Creo and CATIA files are refused with the menu path to STEP. Shape IR compiles by `representation`: `brep_build123d` (default) → build123d STEP/B-Rep; `nurbs_brep` → OCP NURBS B-Rep surfaces (per-patch `bspline` faces); `implicit_sdf` → fogleman/sdf mesh; `manifold_mesh` → manifold3d CSG mesh. B-Rep reps give analytic per-face topology; mesh reps give region-level faces. A STEP import also extracts its B-Rep topology (outward face normals) and feature graph, as the REST upload does, so `cae.setup_static` can name its faces; `step_enrichment` reports the backend and warns when no real topology came out. Publishes a viewer preview |
| `aieng.apply_shape_ir_patch` | **[APPROVAL]** Apply a surgical patch to a project's Shape IR (set_parameter / move_control_point / add_node / remove_node / replace_node / connect / disconnect / change_representation_backend). Atomic + validated; on success recompiles through runtime routing and refreshes verification + object registry. `dry_run` previews without writing. `set_parameter` writes the node's own field when it has one (that is what the compilers read) and its `parameters` map otherwise; it refuses `id`/`name`/`type`/`label` — use `replace_node` — and refuses to change a numeric field's type. `move_control_point` moves a point in its own dimension, including an `extruded_region`'s 2D polygon vertices |
| `aieng.generate_preview` | Regenerate GLB/STL web preview from current STEP — the fix when the viewer shows nothing. A project with no geometry yet is refused with `code: "no_geometry"` rather than a STEP-not-found error |
| `aieng.refresh_semantics` | Re-run the schema + rule validation and report it, grouped by failing artifact. Does **not** re-extract semantics or clear stale flags — see below |
| `aieng.update_validation_status` | Write per-category validation flags |
| `aieng.write_evidence_scaffold` | Initialize `results/evidence_index.json` scaffold |
| `aieng.delete_project` | **[APPROVAL]** Permanently delete a project — its directory + chat sessions/messages. Irreversible. A file it cannot remove (something still holds it open) is reported as `code: "partial_delete"` with the leftovers named, and the project stays listed so the delete can be retried — never as a success |

---

## Recommended workflows

### A — Inspect and understand a project
```
aieng.agent_context { project_id }
```
Read the geometry summary, note any `@artifact:` tokens marked stale, check
`suggested_next_steps`.

### B — CAD generation from scratch
```
1. cad.get_source            { project_id }                                (is there already a base?)
2. cad.set_reference_image   { project_id, image_url }                     (only when modelling a real product/character — sets a reference for every future thumbnail)
3. cad.execute_build123d     { project_id, code }                          [APPROVAL REQUIRED] (mode=replace, default)
4. (inspect the returned thumbnail + named_parts to confirm the shape is right)
```
Set `.label` and `.color` on each part in your build123d code and combine with
`Compound` so the result carries semantic names + readable colors (see the
build123d section above). After step 3 the project is `viewer_ready_glb` and
the web preview is current — no separate `generate_preview` call needed for
agent-built geometry. Step 2 is optional but **strongly recommended** for any
named real-world target: it pins a reference image into the project so every
build's thumbnail shows your model next to the truth.

### B2 — Incremental modeling (the sustainable loop)
```
1. cad.get_source         { project_id }                (source, named_parts, has_base)
2. cad.execute_build123d  { project_id, code, mode: "append" }   [APPROVAL REQUIRED]
3. (check response parts_added / named_parts and the thumbnail; repeat from 1)
```
In append mode the previous model is exposed as `previous_result`; your code adds to
it and must still reassign `result`. The response's `parts_added`, `named_parts`,
`mode`, and `used_base` tell you exactly what this step did — use them to decide the
next step instead of guessing or re-deriving state. Prefer this over resubmitting the
whole script each time.

### C — CAD → CAE simulation pipeline
```
1. aieng.agent_context        { project_id }
2. cae.setup_static           { project_id, material, fix, load }   (one call, see below)
3. cae.generate_mesh          { project_id, mesh_size_mm }
4. cae.prepare_solver_run     { project_id }             (preflight, no execution)
5. cae.generate_solver_input  { project_id }             (write CalculiX .inp deck)
6. cae.run_solver             { project_id }             [APPROVAL REQUIRED]
7. cae.extract_solver_results { project_id }
8. cae.extract_field_regions  { project_id }
9. postprocess.refresh_cae_summary { project_id }
```

If step 4 reports missing artifacts or stale topology references, follow the
`recommended_next_calls` list before proceeding. The solver (`cae.run_solver`)
is only recommended once the preflight is fully ready and remains subject to the
normal approval gate.

**Say the physics, don't hand-translate it (`cae.setup_static`).** The
pre-processing step is where engineering intent used to have no expression: you
had to read a digest of every face's normal and area, pick ids by eye, and
hand-write four JSON patches with NSET names, DOF ranges, and direction vectors.
`cae.setup_static` takes the sentence instead:

```
cae.setup_static {
  project_id,
  material: "Al6061-T6",                                  # library name, or explicit properties
  fix:  "bottom",                                         # or "bolt holes" / "base_plate bottom" / "@face:face_005"
  load: { at: "rib_main top", force_n: 500, direction: "-Z" }
}
```

Understood vocabulary: the six directions (`bottom`/`top`/`left`/`right`/
`front`/`back`, `±X`/`±Y`/`±Z`), `largest flat face`, `bolt holes` (returns the
whole pattern), holes by size (`largest hole`, `6 mm diameter holes`) or side
(`left holes`; refused unless they are in line; `leftmost holes` takes the farthest line), any of those **scoped to a part name** (`"rib_main top"`),
`outermost`/`largest` before a direction (`"outermost top"`, `"largest top"`,
also `topmost`, `"right end"`, `最上`, `最大`) to pick one reading when the outermost and the
largest face that way differ, and explicit `@face:` pointers. Chinese aliases work (`底面`, `顶面`, `螺栓孔`,
`向下`) because that is what engineers here type.

What makes it safe rather than merely convenient:
- It **echoes what it actually bound** — face pointer, surface type, area,
  normal, owning part — so a mis-pick is visible in the response instead of
  three steps later (or never).
- Ambiguous wording is **refused** with the real candidate faces listed, never
  guessed: two same-size faces pointing the same way, or a phrase it cannot
  parse, both return `needs_user_input` + `candidates`. So does a direction on
  a stepped part where the largest face that way is not the outermost one
  (`"top"` of a plate with a rib fused on: the plate face or the rib top?) —
  it used to take the largest, and an agent's 500 N meant for the rib landed on
  the plate.
- A sloped face still resolves when it is genuinely the most `top`-facing
  surface (a triangular gusset's hypotenuse), but is reported as
  `inclined 32° from top` at medium confidence — never as if it were flat-on.
- `force_n: 0` is **refused**: it would converge on an unloaded model and report
  zero stress as a result.

Use `cae.apply_setup_patch` directly for what this does not cover — multiple
load cases, a heat flux, `thermal_cycle`, custom DOF ranges, or hand-tuned NSET mappings.

**The load case as a requirement (`cae.author_load_case` / `cae.apply_load_case`).**
`cad.author_brief` records geometric intent before building; these record the
**physics** intent before analysing — in the same engineering words, plus what
the part must survive:

```
cae.author_load_case {
  project_id, name: "motor_thrust",
  description: "电机推力向下作用在加强筋上，底面用螺栓固定在机架",
  material: "Al6061-T6",
  fix: "底面",
  load: { at: "rib_main top", force_n: 500, direction: "向下" },
  acceptance: { min_safety_factor: 2.0, max_displacement_mm: 0.5 }
}
```

Two properties make this worth more than a sentence in a requirements document:

- **It is checked when written.** Every phrase is resolved against the current
  geometry at authoring time and the resolution is stored with the case
  (`resolved_when_authored`). Wording that cannot be pinned to faces stores
  **nothing** and returns the candidates — so ambiguity is caught while it is
  still cheap to reword, not after a solver run.
- **It is executable.** `cae.apply_load_case { project_id, name }` materialises
  it into the CAE setup exactly as `cae.setup_static` would, so the recorded
  requirement and what was actually solved cannot drift apart.

Acceptance criteria (`min_safety_factor`, `max_stress_mpa`,
`max_displacement_mm`, `max_mass_kg`) are written into the package's existing
`task/design_targets.yaml`, so the normal pass/fail comparison against computed
metrics picks them up — no parallel verdict system. After a solve,
`aieng.agent_context`'s `target_comparison` reports each criterion as
`pass` / `fail` / `unknown` (a criterion whose metric the run did not produce
stays `unknown` with the reason, never a silent pass).

A stress, displacement or safety-factor verdict is given only when the solved
model answers the recorded case: same material, held faces, loaded faces and
total force, on the current geometry. The case's words are read again on the
current shape, and its name plays no part. The safety factor is the library
yield strength divided by the run's peak stress. A mismatch stays `unknown`, and
`notes` names it, e.g. "the run used another force".

The load case lives in the project directory (`cae_load_cases.json`), so it
survives rebuilds and can be authored before geometry exists. Re-authoring the
same name revises it; targets from other load cases and hand-written targets are
preserved. Recording a requirement advances no claim — it does not mesh, solve,
or assert compliance.

### D — Inspect results and explain findings
```
1. aieng.agent_context        { project_id }
2. cae.extract_field_regions  { project_id, field: "stress" }
```
Summarize the high-stress clusters; reference faces with `@face:id` so the user
can click to highlight them.

### E — Parametric modification (design iteration)
```
1. aieng.agent_context     { project_id }
2. cad.edit_parameter      { project_id, featureId, parameterName, newValue }  [APPROVAL]
3. cae.prepare_solver_run  { project_id }   (re-verifies the CAE bindings against the new geometry)
4. cae.generate_mesh       { project_id, mesh_size_mm }
5. cae.generate_solver_input { project_id, run_id: "run_002" }   ← A NEW run id
6. cae.run_solver          { project_id, input_deck_path: "simulation/runs/run_002/solver_input.inp" }  [APPROVAL]
7. cae.extract_solver_results { project_id }
8. cae.compare_runs        { project_id }   ← the before/after you hand over
```

**Re-solving after an edit needs a new `run_id`, and that is not optional.**
Each run owns a directory: its deck, its FRD, its log, its `solver_run.json`,
and a `deck_provenance.json` recording the geometry revision the deck was built
for. Reusing `run_001` either fails (it already exists) or overwrites the
baseline you are comparing against.

Four guards make the wrong path fail loudly instead of quietly:

- `cae.generate_solver_input` refuses an existing run and **names a free
  `run_id`**; `overwrite: true` is the option that destroys the earlier result:
  it removes that run's FRD, `.dat`, log and `solver_run.json` with the old
  deck, so a retained result is never judged against a deck it was not
  solved from. The run then reads as written, not solved.
- `cae.run_solver` refuses a deck built for a different geometry revision
  (`code: "stale_deck"`). Without it, re-running the pre-edit deck reported the
  old numbers as the new ones — measured: **0.0% change on a beam whose
  thickness had doubled**, `status: completed`, nothing flagged.
- `cae.generate_solver_input` refuses a **mesh** built for a different geometry
  revision (`code: "stale_mesh"`, naming both revisions). This is the sibling of
  `stale_deck` one layer down, and it was missing: a deck generated *after* an
  edit is new, so `stale_deck` cannot fire while the mesh underneath it is still
  the pre-edit one. Measured on the reference beam — edit 10 → 20 mm, fresh deck
  for `run_002`, skip step 4, solve:

  ```
  max_displacement:     2.480533 -> 2.480533  (0.0%)
  max_von_mises_stress: 175.746  -> 175.746   (0.0%)
  geometry_changed: true   binding_count_changed: false   warnings: []
  ```

  0.0% change on a doubled thickness, every existing guard passed, nothing
  flagged — the same wrong answer `stale_deck` exists to prevent. Found by a
  cold-start agent reading the docs, not the code: they guarded the deck and
  said nothing about the mesh. **So step 4 is not optional.** A mesh written
  before meshes recorded a revision carries none and keeps the old behaviour
  with a warning, rather than refusing every existing package.
- `cae.run_solver` takes the run from `input_deck_path` when you do not pass
  `run_id`, and refuses if the two disagree (`code: "run_id_conflict"` — the
  other two guards name their codes, so this one does too: an agent that
  receives it should be able to find it here). It used to default to `run_001`
  whatever deck it was given, so solving run_002's deck wrote its results over
  run_001's.

`results/computed_metrics.json` records `metrics_source.run_id` and the
in-package FRD, so an exported package can still say which run supports which
number. Two rules keep that record from pointing at the wrong artifact:
`cae.extract_solver_results { run_id }` reads **that run's** FRD or refuses —
it never falls back to the newest result from another run and stamps the
requested id on it; and `cae.run_solver` names the package member as the
metrics' source only when this run's FRD actually landed there (with
`overwrite: false` over an existing result it does not, and says so). `aieng-ui/backend/tests/test_acceptance_edit_resolve_compare.py` runs
this whole chain against real CalculiX and checks the comparison against beam
theory, not against `status == "completed"`.

**Step 8 exists because the package cannot answer "what changed" on its own.**
`results/computed_metrics.json` is a single fixed path, so the re-solve's
extraction replaces the baseline's numbers; the FRD that produced them survives
under `simulation/runs/run_001/outputs/`, but digging it back out was the
reader's problem. `cae.compare_runs` re-derives **each** side from its own run's
FRD and prints the geometry revision beside it, so the two failure modes stay
visible rather than reading as an answer:

- both decks built for the **same** revision → `geometry_changed: false` plus a
  warning that this compares two solves of the same geometry. That is exactly
  what the stale-deck defect looked like (0.0% change on a doubled thickness);
- a deck with **no** recorded revision → `geometry_changed: null`, never `0`.

**Each deck also records WHICH faces it bound** (`deck_provenance.json`'s
`setup_bindings`, keyed by BC/load id rather than the generated NSET name), and
`cae.compare_runs` reports `binding_count_changed` beside `geometry_changed`.
Losing two of four bolt holes between runs means the second run solved a
different restraint, and no resize produces that.

It compares the **count**, deliberately not the face ids. An id test looked
right and was wrong: an edit that moves a bound face retires its id, so
deterministic re-resolution correctly assigns a new one, and comparing ids
therefore fires on the very shapes the rebind exists to support. Measured on a
thin-wall housing, the load went from `face_011` (3996 mm² = 74x54) to
`face_013` (3264 mm² = 68x48) — the **same** inner floor face, resized exactly
as a wall going 3 mm to 6 mm dictates. Flagging that would have called a
correct comparison invalid, on the canonical bracket too. `null` means one deck
recorded no bindings, which is not the same as "it bound nothing".

The same comparison is a section of `report.generate`'s HTML ("Design Change
(Before / After)"), which is the form a user is actually handed. A project with
one run gets the refusal text there rather than an empty table — "there is
nothing to compare yet" is the useful answer, and a blank section would read as
"nothing changed".

---

## Approval-gated tools

CAD creation and ordinary editing use **one confirmation at the modeling-plan
boundary**, not one approval per execution step. The confirmation must use an
interactive control in the connecting agent; do not merely print a question and
end the conversation. Before the first
`cad.execute_build123d`, `cad.edit_parameter`, `cad.replace_part`,
`cad.remove_part`, or `cad.refine` call for a new request:

1. Present a concise modeling plan: intended parts/features, important
   dimensions/assumptions, and the expected CAD mutations.
2. Prefer the agent's native interactive question tool when available:
   Claude Code `AskUserQuestion`, Codex `request_user_input`, or the equivalent.
   Offer **Approve plan**, **Revise plan**, and **Cancel**; include a free-form
   revision path when the client supports it.
3. If no native question tool is available, call `cad.confirm_modeling_plan` so
   the MCP client displays its permission dialog. Do not invoke a CAD mutation
   if the user denies or cancels.
4. After approval, continue in the same task and iterate within that approved
   plan without asking again for every CAD tool call.
5. Ask for a new plan confirmation if the goal or mutation scope changes
   materially. Small corrective iterations discovered during visual/design
   review remain inside the approved plan.

Writing "please confirm" is not confirmation, and the original modeling request
does not itself approve the plan. Never end the conversation merely to wait for
a plain-text confirmation.

High-risk operations remain individually `[APPROVAL REQUIRED]`:
`cad.restore_snapshot`, `cae.run_solver`, `aieng.delete_project`, and
`aieng.apply_shape_ir_patch`.

---

## Stale-artifact warnings

After a geometry edit, `aieng.agent_context` reports an **`edit_impact`** block —
`stale`, the geometry revision and the last validated one, the tool that
triggered it, and the `@artifact:` references needing revalidation. When it is
stale the same fact is raised as a top-level `warnings` entry and a
`next_decision_focus` item, because a signal buried in a sub-block is not a
signal. Treat it as "the bindings must be re-verified before this run means
anything":
```text
1. cae.prepare_solver_run    { project_id }   (re-verifies every @face: binding)
2. cae.generate_solver_input { project_id }
3. cae.run_solver            { project_id }   [APPROVAL REQUIRED]
```
The flag is cleared by a **successful CAD write** — `cad.execute_build123d`,
`cad.replace_part`, `cad.remove_part`. Note `cad.edit_parameter` sets it and
does not clear it, so a parametric edit leaves it standing until the next build;
that is harmless, because the preflight re-verifies bindings by face signature
rather than trusting the flag (see the CAE guide).

**`aieng.refresh_semantics` does not clear it, despite its name.** It runs the
package's schema + rule validation and reports; it touches no semantic artifact
and no stale flag. It used to be documented here as step 1 of the fix, which
made the recipe a no-op — and, until it was fixed, calling it also overwrote a
`viewer_ready_glb` project with `validation_failed` (the sidebar's "Needs
attention"), because at the time every agent-built package failed that
validation on writer/schema drift (#513, now closed — a freshly built package
validates with 0 failures).

**Every tool that changes geometry records it** —
`opt.writeback_to_shape_ir` and `aieng.apply_shape_ir_patch`
included — it replaces the whole body with the optimized one, so it marks every
downstream CAE artifact stale and names itself as the trigger. It used to record
nothing: the package still said `geometry_modified: false` from the previous
solver run while the 30-face bracket had become a one-face mesh proxy, and the
solver was blocked only because the old face ids happened to vanish. Safety by
accident is not safety.

---

## If the backend (port 8000) is unreachable

You may see `{"status": "error", "code": "connection_refused"}` or timeouts when
`AIENG_BACKEND_URL` is set — the FastAPI backend is not running.

**Do NOT restart processes yourself.** Tell the user and ask them to start it:
```powershell
conda activate aieng311
cd aieng-ui/backend
uvicorn app.main:app --reload --port 8000
```
Verify with `aieng.list_projects`. Note: if the backend is down, the MCP server
**falls back to in-process execution automatically** — tools still work (no live
UI), so you can usually continue regardless.

The fallback is fast in both failure modes: the server probes `/api/health`
(5s) before committing to the long forward timeout, so a **hung** backend (port
still open, never replies) falls back in seconds instead of blocking the full
900s read timeout. A backend that is merely **busy** with a long solver run
still answers health, so real work is never cut short.

---

## .aieng package structure (reference)

The backend manages all package I/O; never read it directly. Structure:
```
<project_id>.aieng   (ZIP)
├── manifest.json            format identity: model_id, format_version, units, resources, created_by (built by `aieng.package.build_manifest`; `metadata.json` — project name/status/timestamps — lives in the project DIRECTORY, not in the package)
├── geometry/                source.py, sdf_source.py / manifold_source.py, shape_ir.json, generated.step, preview.stl/.glb, topology_map.json
├── graph/                   aag.json, feature_graph.json, interface_graph.json, brep_graph.json
├── state/                   revalidation_status.json (stale-artifact flags)
├── diagnostics/             shape_ir_verification.json, shape_ir_patch_report.json
├── registry/                object_registry.json (Shape IR node ↔ topology/mesh/viewer ids + params)
├── analysis/                computed_metrics.json, field_regions.json (solver-neutral CAE), cae_result_map.json (CAE ↔ topology/node), topology_optimization.json, design_study_problem.json
├── patches/                 (optional) design_candidates/<candidate_id>.json (proposed, validated, NEVER auto-applied)
├── candidates/              (optional) <candidate_id>/ derived design-study workspace (patch.json, geometry/shape_ir.json, provenance/, analysis/evaluation.json) — never overwrites baseline
├── provenance/              conversion_manifest.json (converter + geometry_execution record)
├── assembly/                (optional, multi-part) assembly_ir.json, part_registry.json, connection_graph.json, interface_resolution.json
├── simulation/              setup/deck artifacts, including assembly_cae_setup_draft.json, assembly_cae_model.json, optional assembly_calculix.inp
├── cae/                     setup.json, mesh_params.json, simulation/ (CalculiX .inp/.frd)
├── results/                 computed_metrics.json, field_regions.json, evidence_index.json
└── audit_log.jsonl          append-only action history
```

**Never hand-roll a package member the format library already writes.** The CAD
path used to create `manifest.json` as `{"schema_version": "0.1"}` instead of
calling `aieng.package.build_manifest`, so every agent-built package failed
`aieng.validate` and the library's AI summary writer reported each one as
`unknown_model`. A package built through the library's own path validates
completely (measured: 0 failures of 57 checks), so when a member disagrees with
its schema, suspect the writer first — but not always: of the ten members that
disagreed, nine were the writer's fault and one was the schema's. `manifest.json`
indexes solver-run artifacts under their run id
(`simulation.runs.<run_id>.<artifact>`), which is three levels deep; both readers
already walked the tree to leaf strings recursively and the schema's own
description already said "nested maps of package-relative paths", but the schema
spelled two levels out by hand. The resource index is now recursive.

**A field name is part of the contract.** `simulation/cae_mapping.json` records
which CAE setup entity each NSET serves under **`maps_to.cae_target_id`** — the
`id` of a boundary condition in `parsed_boundary_conditions.json` or a load in
`parsed_loads.json`. It used to be called `feature_id`, and the value was never
a feature: all three producers wrote the BC/load id, all eight consumers joined
it against `setup.boundary_conditions[].target_feature`, and not one looked it
up in `graph/feature_graph.json`. So the validator rejected every package the
workbench builds and was right to — a consumer that believed the name would join
against the feature graph and find nothing. Read the field through
`aieng.simulation.cae_mapping_writer.mapping_target_id`, which falls back to the
historical spelling so packages written before the rename still solve.

A legacy stub manifest is upgraded automatically on the next CAD write
(additive; declared fields are kept), and
`scripts/backfill_package_manifests.py` repairs packages that will not be
rewritten. A freshly built package now has **no** known drift;
`tests/test_package_conformance_ratchet.py` still compares per member against a
recorded baseline, so a new writer that invents an undeclared field fails with
the member named.

### Design study v0 (optional, parameter studies)

*Experimental: its `opt.*` candidate-loop tools are listed only with
`AIENG_MCP_EXPERIMENTAL_TOOLS=1` (see Tool taxonomy).*

A package MAY carry `analysis/design_study_problem.json` — a backend contract for an
**agent-guided parameter design study**: design variables (with bounds / allowed values /
`safe_to_modify` / `semantic_role`), plus constraints and an objective that are **recorded, not
executed**. Proposed parameter changes live under `patches/design_candidates/<candidate_id>.json`.
This is **contract + validation only**: `POST /api/projects/{id}/design-study/validate` (or a
recompile) validates the problem (`diagnostics/design_study_problem_diagnostics.json`) and every
candidate (`diagnostics/design_study_candidate_validation.json`) — checking bounds, allowed values,
`safe_to_modify`, **protected interface variables**, `max_variables_per_candidate`, assembly
`selected_part_id` scope, and reasoning. **No optimization/search is run, no candidate is applied,
no geometry is recompiled, no CAE is run, and the baseline geometry is never modified.** Valid
candidates are normalized (`applied:false`) but not applied.

A validated candidate can then be **explicitly executed** into a derived workspace via
`POST /api/projects/{id}/design-study/candidates/{candidate_id}/run` (PR2). This applies the
patch to a DEEP COPY of the baseline Shape IR, writes `candidates/<id>/` (patch + derived
`geometry/shape_ir.json` — or `parts/<part>/geometry/shape_ir.json` for assembly part-scoped —
+ provenance + `analysis/evaluation.json`), and, when `compile` is enabled (default), recompiles
the candidate in a **throwaway copy** of the package so the baseline package's geometry artifacts
are never created or overwritten. Each run appends a deterministic `iter_NNN` record to
`analysis/design_study_iterations.json` and rebuilds `diagnostics/design_study_report.json`.
Execution is explicit and single-shot — **no optimizer/search/Pareto loop, no CAE, and no
candidate is ever auto-promoted into the baseline** (`baseline_modified:false` everywhere; best a
valid candidate reaches is `refine_candidate`).

Candidate evidence can be **explicitly evaluated** (PR5) via
`POST /api/projects/{id}/design-study/candidates/{candidate_id}/evaluate`, or refreshed
automatically by ranking when candidate-local evidence exists. This reads only artifacts under
`candidates/<id>/` — neutral/static metrics, optional `field_regions` / `cae_result_map`,
geometry execution manifest, and assembly/proxy evidence — then writes
`candidates/<id>/analysis/evaluation.json` plus
`candidates/<id>/diagnostics/evaluation_report.json`. The evaluator normalizes mass, volume,
max stress, max deflection, minimum safety factor, and optional compliance/stiffness proxies;
keeps units, load-case ids, and source paths; uses worst-case stress/deflection and lowest
safety factor across load cases, and surfaces which case controlled each metric in a
first-class `load_case_summary` (per-metric `controlling_load_case_id` + `load_cases_considered`,
mirrored as `controlling_load_cases` in the report) — a metric absent from every load case stays
`unknown` and is never fabricated; and marks proxy assembly evidence lower confidence with
`contact_physics_modeled:false` and `bolt_preload_modeled:false`
honesty. It never runs a solver, never recompiles geometry, never mutates baseline artifacts,
and never promotes a candidate.

Candidate proposal hints can be **explicitly generated** (PR6) via
`POST /api/projects/{id}/design-study/hints`. This reads the design-study variables,
candidate evaluations/ranking/scoring diagnostics, optional CAE/topopt maps, and assembly
recommendations, then writes `analysis/design_study_candidate_hints.json` plus
`diagnostics/design_study_candidate_hints_report.json`. Hints are structured and
machine-readable (`adjust_parameter`, `protect_parameter`, `rerun_evaluation`,
`request_user_input`, `stop_no_safe_hint`) with `variable_id`, direction, magnitude,
priority, confidence, evidence links, and safety notes. The hint layer is advisory only:
it never creates candidate patches, never runs optimization/search, never executes
candidates, never runs CAE, never ranks or accepts candidates, and never mutates geometry
or baseline artifacts. Low-confidence/proxy evidence leads to conservative hints and
explicit `contact_physics_modeled:false` / `bolt_preload_modeled:false` honesty notes.

**Executed candidates can be ranked** (PR3) via `POST /api/projects/{id}/design-study/rank`.
This reads the iteration history and per-candidate evaluation artifacts (building/refreshed from
candidate-local evidence when safe), classifies each candidate
as `feasible` / `infeasible` / `unknown` / `failed`, scores them against the problem objective
and constraints, and writes `analysis/design_study_candidate_ranking.json` +
`diagnostics/design_study_scoring_report.json`. Ranking is **advisory only** — it does not
search or propose new candidates, does not recompile geometry, does not run CAE, does not
promote any candidate to the baseline, and missing metrics honestly produce
`needs_more_evaluation` / low-confidence outcomes. The best candidate is selected only when
it is feasible, improves the objective, and has high-confidence metrics; otherwise
`best_candidate_id` is `null` and `safe_to_accept` is `false`.

**A ranked candidate can be explicitly accepted** (PR4) via
`POST /api/projects/{id}/design-study/candidates/{candidate_id}/accept`. This copies the
candidate's derived workspace into `accepted/<candidate_id>/` (patch, derived Shape IR,
evaluation, and acceptance provenance) and writes `analysis/design_study_acceptance.json` +
`diagnostics/design_study_acceptance_report.json`. Acceptance is **explicit and gated**:
- The candidate must be the `best_candidate_id` (or `override_unsafe` must be explicitly set).
- The candidate must be `feasible`; `failed` / `infeasible` / `unknown` candidates are rejected.
- The candidate workspace artifacts must exist.
- **Baseline geometry is never overwritten.** The accepted candidate is a derived design artifact
  only; production approval is **not** claimed.

**Candidate CAE evaluation request** (explicit, candidate-local) via
`POST /api/projects/{id}/design-study/candidates/{candidate_id}/cae-evaluate`. Derives
a candidate-local CAE setup from the baseline, normalizes existing candidate-local
neutral metrics into `candidates/<candidate_id>/analysis/evaluation.json`, and optionally
refreshes ranking. Solver execution is disabled by default and best-effort when enabled.
Baseline CAE artifacts are never overwritten.

**Canonical demo + regression** (`aieng-ui/backend/tests/test_design_study_demo.py`) exercises
the full PR1–PR5 pipeline end-to-end using deterministic static/neutral metrics (no external solver):
- Fixture: `aieng-ui/backend/tests/fixtures/design_study_demo/` — bracket-like baseline Shape IR,
  4 variables (wall_thickness, rib_thickness, fillet_radius, bolt_dia), 5 candidates:
  - `candidate_good` — valid, improves volume, within constraints
  - `candidate_bad_bounds` — rejected (out of bounds)
  - `candidate_protected` — rejected (protected variable)
  - `candidate_unknown` — valid but no metrics → `unknown`
  - `candidate_infeasible` — valid but stress violation → `infeasible`
- Full-flow test: validate → execute all 5 → inject static evaluations → rank → accept best.
- Hints path: explicit hint generation produces protected-variable, stress/safety, and
  rerun-evaluation hints without creating patches or modifying baseline geometry.
- Unsafe-data test: only bad candidates → ranking says no viable candidate → acceptance blocked.
- Missing-ranking test: acceptance without prior ranking → `needs_user_input`.

Design-history promotion and the Gaussian-process surrogate proposer were
removed in the 2026-12 trim (#579): nothing outside their own tests called them.

**Related docs:**
- [`aieng/docs/demo_catalog.md`](aieng/docs/demo_catalog.md) — canonical demos and regression flows
- [`aieng/docs/showcase_gallery.md`](aieng/docs/showcase_gallery.md) — showcase with demo talking points
- [`aieng/docs/showcase_gallery.json`](aieng/docs/showcase_gallery.json) — machine-readable gallery manifest
- [`aieng/docs/backend_capability_matrix.md`](aieng/docs/backend_capability_matrix.md) — capability status snapshot

A lightweight backend stability gate checks that canonical demos, artifact names, and honesty boundaries stay in sync:
```bash
pytest aieng/tests/test_backend_stability_gate.py -q
```
This is a consistency smoke test, not a production certification suite.

### Assembly IR v0 (optional, multi-part)

A package MAY carry `assembly/assembly_ir.json` — a backend representation of a **multi-part
assembly**: parts (+ roles / placements / materials), interfaces, and **simplified connections**
(`rigid_tie` / `bonded` / `bolted_proxy` / `welded_proxy` / `contact_proxy` / `spring_proxy`).
Connections are **PROXIES, not full nonlinear contact** — there is no bolt preload and no real
contact physics. When present, the backend best-effort writes
`diagnostics/assembly_validation.json`, `assembly/part_registry.json`,
`assembly/connection_graph.json`, and a solver-neutral `simulation/assembly_cae_setup_draft.json`
(auto on recompile, or via `POST /api/projects/{id}/assembly/process`). Schema:
`aieng/src/aieng/schemas/assembly_ir.schema.json`. Single-part packages are unaffected.

**Authoring the IR (no approval; experimental tools, listed only with
`AIENG_MCP_EXPERIMENTAL_TOOLS=1`).** An agent builds the IR incrementally from a
package's named CAD parts (these tools mutate only assembly metadata, no
geometry, no approval):
- `cad.define_part { project_id, geometry_ref, role }` — adds a part and links it
  to a named solid (verifying the ref against the topology and reporting
  `geometry_ref_known` true/false/null — never fabricated).
- `cad.define_interface { project_id, part_id, semantic_role, face_ids }` —
  binds a part to specific B-Rep faces (`@face:*` from the brep graph /
  `agent_context`), verified against the model topology (`face_ids_known`). This
  is what makes a mate *geometric*.
- `cad.define_mate { project_id, connection_type, part_a, part_b, interface_a,
  interface_b }` — adds a connection between two **already-defined** parts (a mate
  to an undefined part is refused; proxy connections always carry honest
  `limitations`). When it references interfaces, the response includes the
  resolved `connection_geometry` verdict (`plausible` / `warning` / `invalid` /
  `insufficient_data`). Optionally add a **`mate_predicate`** (`concentric`
  shaft-in-bore / `tangent` gear-mesh / `coincident` faces-flush / `clearance`)
  with `mate_tolerance_mm` (+ `expected_clearance_mm` for `clearance`) to VERIFY
  the engineering relationship against the resolved geometry — a violated
  predicate marks the connection `invalid` (e.g. gear pitch circles that don't
  meet). Needs cylindrical `@face` interfaces for concentric/tangent.

Each call re-validates and refreshes the derived registry / connection graph /
CAE draft; with interfaces present it also resolves interface geometry and
validates connection geometry (the same two-step as `POST /assembly/process`).
Authoring stays inside the v0 honesty contract: representation + validation only
— no contact physics, no bolt preload, no solver.

**`aieng.agent_context` reports the assembly.** Its `assembly` block states
whether the project is one at all (`present`), the part / interface / connection
counts, a `connection_status` tally, and — compactly — only the connections that
are NOT `plausible`, each with its status and reasons, plus the CAE draft's
`needs_user_input` and the standing honesty flags. A connection classified
`invalid` also raises a top-level `warnings` entry and a `next_decision_focus`
item, so a refused joint cannot be missed by an agent reading its session
context. The block's `interfaces` field carries the interface-coverage verdict
(`safe_for_solver` + the ok/warning/blocking tally); an interface that resolves
to an empty node set makes `safe_for_solver` false and likewise raises a
top-level warning.

When per-part / package topology maps are available, the same call also **resolves interfaces
and validates connection geometry** (geometry-validation only — still no contact/preload/solver):
it resolves each interface's `topology_refs` to bbox/centroid/normal/area, applies the part
transform into world coordinates (`assembly/interface_resolution.json`), and judges each
connection's plausibility from centroid distance / bbox overlap / normal alignment / semantic-role
fit → `geometry_status` ∈ plausible / warning / invalid / insufficient_data
(`diagnostics/assembly_connection_geometry.json`). Invalid connections are marked `disabled` +
`needs_user_input` in the CAE setup draft and are not solver-enabled in
`simulation/assembly_cae_model.json`. Unresolved refs are reported honestly, never invented.

**A joint across a gap is `invalid`, not a warning.** Proximity is judged relative
to the interface size, which is the right question for "are these plausibly near
each other" and the wrong one for a joint: a `rigid_tie` / `bonded` /
`welded_proxy` / `bolted_proxy` whose two interfaces do not touch cannot exist at
any scale, so it is classified `invalid` (`joint_across_gap`) and the existing
disable gate fires. Measured on a dogfood gearbox, a `bonded` tie between faces
20 mm apart previously scored only `warning` — 20 mm is small next to their
162 mm interface diagonal — and stayed solver-enabled, transferring load across
empty space (stiffer than reality, in the non-conservative direction) with
`needs_user_input: []`. `spring_proxy` is deliberately exempt: connecting distant
parts is what a spring is for.

The same pass also writes **pre-solver interface-NSET quality diagnostics**
(`diagnostics/assembly_mesh_interface_diagnostics.json`): per interface it flags
`empty_interface` (resolves to no usable faces → empty node set, **blocking**),
`partial_resolution`, `sparse_interface` (undersampled), `disconnected_interface`
(faces form >1 region), and `over_broad_interface` (spans the part), each with
actionable remesh/re-pick guidance. `safe_for_solver` is false when any interface
is blocking, and empty interfaces add a `needs_user_input` entry to the CAE draft
(same gate as invalid connections). It is a geometry-coverage proxy — it meshes
nothing, runs no solver, and is not a mesh-convergence guarantee.

`sparse` and `over_broad` are judged by **area** — `coverage_fraction` =
interface area ÷ the part's bbox surface area, i.e. how much of the part's
boundary the selection ties down — not by face count or bbox diagonal, so a
warning describes a defect rather than a geometry: one substantial planar face is
the normal result of `cad.define_interface`, and a ring-shaped rim carries the
part's own diagonal while covering 5% of its surface. One shape-agnostic number
does the whole job: a curved face that wraps the body needs no curvature signal
and no per-axis span test (both degenerate — a cylinder's lateral area is π ×
its own bbox cross-section however little of the part it is, and a per-axis span
test is satisfied by any face of a thin part). So a journal band (9%) and a thin
disc's press-fit rim (7%) stay clean while the entire shaft surface (74%) is
flagged. Measured on a dogfood gearbox, this took four correctly-authored
interfaces from 4 warnings / 0 ok to 1 ok plus three warnings that each name a
real problem.

Assembly CAE v0 then produces a **solver-neutral simplified proxy model**:
`simulation/assembly_cae_model.json` plus
`diagnostics/assembly_cae_model_diagnostics.json`. Solver deck generation is optional and
best-effort: `simulation/assembly_calculix.inp` is written only when enabled simplified
connections and actual per-part mesh refs exist; otherwise
`diagnostics/assembly_solver_deck_generation.json` records `skipped`. Solver execution is
also optional; v0 normalizes generic/fake assembly results when provided, otherwise writes
`diagnostics/assembly_solver_execution.json` with `solver_executed:false`. Assembly results map
to parts/interfaces/connections/source_ir_node with confidence in
`analysis/assembly_result_map.json` and `diagnostics/assembly_result_mapping.json`.

**Bolt preload (contract + honest report).** A bolted connection MAY carry an
explicit `preload` block (`axial_force_n`, optional `method`/`fastener_id`) in the
Assembly IR; it is **never inferred** from a bolt designation or BOM/standard-part
entry. `diagnostics/assembly_bolt_preload.json` records, per bolted connection,
the preload intent + whether it is actually modeled, linked to connection /
interface / fastener IDs. In v0 the simplified proxy deck cannot apply pretension
(no solid bolt geometry / `*PRE-TENSION SECTION`), so intents are reported
`unsupported` and `bolt_preload_modeled` stays **false** — it flips true only when
a connection's preload is actually represented in a generated deck, never from
intent alone. No fatigue / loosening / torque-to-preload claim is implied.

Assembly-aware topology optimization v0 is **explicit execution only**:
setup writes `analysis/assembly_topopt_problem.json`,
`diagnostics/assembly_topopt_derivation.json`, and, when supports+loads are safe,
`analysis/topology_optimization_problem.json`. A separate explicit backend helper
`run_assembly_topology_optimization(package_path, ...)` — exposed through
`opt.run_assembly_topology_optimization` and
`POST /api/projects/{project_id}/assembly/topology-optimization/run` — consumes
those artifacts, calls the existing single-part SIMP optimizer, and writes:
- `analysis/assembly_topology_optimization.json`
- `diagnostics/assembly_topopt_execution.json`
- `diagnostics/assembly_post_optimization_verification.json`
- `analysis/assembly_optimization_summary.json`
- `analysis/assembly_design_recommendations.json`
- `diagnostics/assembly_postprocess_report.json`
- `analysis/assembly_next_actions.json`
- `parts/<selected_part_id>/analysis/topology_optimization.json`
- `parts/<selected_part_id>/geometry/optimized_shape_ir.json` when writeback is safe

This optimizes **one selected `design_part` only**. Reference, fixture, fastener,
load-source, frozen, and non-editable parts are rejected. Mounting/bolt/weld/contact/
mating connector regions are passed through as preserve masks when their grid cells
are known; unmapped preserve regions are warned, never silently ignored. Writeback
creates a selected-part derived artifact and does **not** overwrite package-level
geometry or reference parts. Post-optimization verification checks that only the
selected part got derived artifacts, that preserve interfaces stay traceable (or
warn honestly when they do not), and that proxy/contact/preload limitations are
still explicit. It does **not** certify physical interface equivalence.
After verification, a best-effort rule-based postprocess pass writes structured
assembly design recommendations and a postprocess report. These are advisory
only: they do not rerun topopt automatically, do not mutate geometry, and do
not certify downstream export/reconstruction safety beyond the same proxy-model
honesty boundaries.

Canonical backend regression/demo fixture: `aieng-ui/backend/tests/fixtures/assembly_topopt_demo/`
plus `aieng-ui/backend/tests/test_assembly_topopt_demo.py`. It exercises the full
backend-only loop on a deterministic proxy-based assembly:
`/assembly/process` → `write_assembly_topopt_problem(...)` →
`/assembly/topology-optimization/run` → post-optimization verification + recommendation/report writeback, and also pins the unsafe-data
`needs_user_input` path where no standard problem is emitted and no geometry is
overwritten. Run it with:
`pytest aieng-ui/backend/tests/test_assembly_topopt_demo.py -q`

All outputs keep `production_ready:false`, `contact_physics_modeled:false`, and
`bolt_preload_modeled:false`. Future work: real nonlinear contact modeling, bolt preload,
assembly meshing improvements, and simultaneous multi-part topology/size optimization.

**Advisory multi-part topopt problem (v0).** `write_multipart_topopt_problem(package_path,
selected_part_ids=[...])` (and the pure `derive_multipart_topopt_problem`) derive a
**reviewable** multi-part topology/size problem for **explicitly selected** design parts →
`analysis/assembly_multipart_topopt_problem.json` + `diagnostics/assembly_multipart_topopt_derivation.json`.
It preserves frozen/reference/fastener/load-source/fixture parts (marked non-design), derives
per-part design spaces + topology/sizing variables, and records coupled connections + a recorded
(not executed) objective. It **refuses honestly** (`status:needs_user_input`) on no selection,
unknown/non-optimizable/ambiguous (design-and-frozen) parts, or a design-design coupling whose
interface constraints are missing/unresolved. Advisory only: **no optimizer execution, no
auto-acceptance, no baseline promotion** (`optimizer_executed:false`, `baseline_modified:false`,
`production_grade_simultaneous_optimization:false`).

---

## Fallback mode — when you do not have MCP tools

Some agent clients (notably **Kimi Code CLI** in its default configuration) do not
automatically load user-defined MCP servers. If `aieng.list_projects` is not in
your tool list, follow this fallback path.

### Environment topology (know where things are)

| Service | Address | Purpose |
|---------|---------|---------|
| React UI | `http://localhost:5173` | The workbench front-end |
| FastAPI backend | `http://localhost:8000` | API + MCP bridge + static assets |
| Platform data | `aieng-ui/data/` | Projects, runtime config, logs |
| Projects root | `aieng-ui/data/projects/` | One folder per project |
| Conda env | `aieng311` | Where build123d / OCP live |

### Running build123d without MCP

Use the provided runner so exports are handled exactly like the backend does
(including `binary=True` for GLB):

```bash
conda activate aieng311
cd aieng-ui/backend/scripts
python agent_build123d_runner.py my_model.py --out-dir ./output
```

Output files:
- `output/result.step` — AP214 STEP
- `output/result.stl` — binary STL
- `output/result.glb` — **binary** GLB (if export succeeded)
- `output/topology.json` — face / solid entities with labels

### Registering the model in the UI without MCP

After you have a STEP file (and optional preview GLB/STL), import it as a proper
project so the React UI can display it:

```bash
conda activate aieng311
cd aieng-ui/backend/scripts
python agent_import_project.py ../../output/result.step \
    --name "My Model" \
    --preview ../../output/result.glb \
    --project-id my_model_001
```

**Pass the GLB, not the STL.** The runner already wrote a real binary GLB, and it
is the format the viewer renders properly — the project then lands as
`viewer_ready_glb` instead of `viewer_ready_stl`. `--data-root <dir>` imports
into a different platform data directory (useful for a scratch run).

This atomically:
1. Creates the `.aieng` package.
2. Runs topology + feature-graph enrichment.
3. Creates the project directory + `metadata.json`.
4. Copies the preview into `viewer/`.
5. Updates the project status to `viewer_ready_*`.

Refresh the UI (`http://localhost:5173`) and the project will appear.

Both commands are covered end-to-end by
`aieng-ui/backend/tests/test_fallback_scripts.py` — run it after touching either
script. They had drifted out of working order precisely because nothing
exercised them.

### Kimi Code CLI specific notes

Kimi Code CLI does **not** read `.mcp.json` automatically (unlike Claude Code).
To give Kimi the workbench MCP tools, you must either:
- Use Kimi's settings UI to add the MCP server defined in `.mcp.json`.
- Or accept fallback mode and use the scripts above.

### Direct REST API (last resort)

If you need to trigger backend actions without MCP, the backend exposes standard
HTTP endpoints. The most useful ones for agents:

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/api/health` | GET | Backend status, tool count |
| `/api/projects` | GET | List projects |
| `/api/projects` | POST | Create empty project |
| `/api/projects/{id}/upload` | POST | Upload STEP or `.aieng` |
| `/api/projects/{id}/cad-preview` | GET | Stream GLB/STL preview |
| `/api/projects/{id}/agent-context` | GET | Full geometry + CAE context |
| `/api/agent/invoke-tool` | POST | Run any MCP tool by name (emits UI events) |

Example — invoke a tool directly:
```bash
curl -X POST http://localhost:8000/api/agent/invoke-tool \
  -H "Content-Type: application/json" \
  -d '{"tool": "cad.execute_build123d", "input": {"project_id": "...", "code": "..."}}'
```

---

## Review lens — the defect patterns this codebase actually produces

Seven patterns account for most of the real defects found by dogfooding this
workbench. Each is stated with the question that detects it and a measured
instance, because the abstract version is easy to nod at and hard to apply. Use
this when reviewing a PR, and when reviewing your own work before opening one.

None of these make a test fail. Every instance below shipped through green CI.

The bracketed id on each heading is shared with
`.github/instructions/code-review.instructions.md`, so the
automated reviewer is told about the same seven; a test asserts the two lists are
equal rather than merely non-empty.

### 1. `undocumented-path` — a path the docs advertise that no test exercises

**Ask: `grep -rln <tool-or-script-name>` — does anything but the docs mention it?**

Four documented chains were dogfooded; all four were broken. The no-MCP fallback
scripts were referenced by exactly one file in the repo — AGENTS.md, which
advertises them to agents that have no other way in — and the first command in
the documented sequence died with `NameError` on an unsubstituted placeholder.

### 2. `by-construction` — a threshold satisfied by construction, not by defect

**Ask: what does this rule say about a CORRECT input?**

Two shapes, both bad:
- *fires on every correct input* — `face_count <= 1` flagged one planar face as
  "undersampled", which is exactly how `cad.define_interface` is meant to be
  used: 4 of 4 correct interfaces warned, so the one genuinely blocking finding
  was ignored with them;
- *never fires when it should* — a load on a plate is perpendicular to its two
  largest dimensions by definition, so the 2D projection dropped it every time.

A bbox's thinnest axis is the *part's* thin direction, so it can never be an
inclined face's normal. Watch for a proxy quantity that is degenerate for the
shape at hand.

### 3. `silent-substitute` — a substitute instead of an honest refusal

**Ask: when this cannot do what was asked, does it say so, or does it do something else?**

The 2D topology-optimization derivation answered `status: "ok"` carrying a
textbook `cantilever` preset for a real 500 N bracket — and `writeback` would
then have made that fiction the part's geometry. Worse than failing. The 3D
derivation in the same module already refused correctly: **when two sibling code
paths disagree about honesty, the honest one is the spec.**

### 4. `asked-a-got-b` — the caller asked for A and silently got B

**Ask: is every documented input actually read, at a point where it can still matter?**

`design_space_node` was documented on `problem`, read only from the top level,
and `problem` is merged *after* derivation — so a caller requesting the whole
envelope got the default and no indication why. Its cousins: an explicit `0 N`
load read as "missing" and defaulted to 1 N, and `float("nan")` passing a numeric
coercion.

### 5. `invented-data` — invented data that looks declared

**Ask: if a default stood in for missing input, can the caller tell?**

With no modulus in the parsed artifacts, a synthesized material became
69000 MPa / 0.33 / 2700 — generic aluminium, indistinguishable from a stated
value, in a setup that feeds the static solver. The fallback is fine; the silence
is not. Record what was assumed (`assumed_properties`) instead of removing the
fallback, so behaviour is unchanged and the data stops lying.

### 6. `safety-by-accident` — the gate held, but not because the rule fired

**Ask: is this gate holding because the rule fired, or because of an unrelated coincidence?**

`opt.writeback_to_shape_ir` replaced a 30-face bracket with a one-face mesh proxy
and recorded no geometry change at all. The solver was still blocked — but only
because the old face ids happened to vanish. Different geometry with colliding
ids would have sailed through. A gate that works by luck is not a gate.

### 7. `stale-artifact` — a stored artifact older than the logic that reads it

**Ask: was this file written by today's code?**

The feature graph is written once and served as current forever. A constant that
dimensions the plate *and* positions the rib was reported `scope: "local"` — "the
safe single-part edit" — because the graph predated the binder that would have
caught it, and the scope-risk gate reads the same graph. Prefer recomputing a
cheap derived fact at read time; it is self-healing when the logic improves.

### Two habits that caught defects repeatedly

- **When a fix turns a failure into a success, confirm the success has the reason
  you intended.** Fixing the face-normal inference made a refusal become
  `status: ok` — which turned out to be a face *outside* the design space reading
  as *on its boundary*, a worse bug hidden behind the first.
- **A test that had to change the physics to make the feature work is evidence
  the feature is broken.** Next to the tests asserting the cantilever
  substitution sat one whose comment read "rewrite the load to act in-plane (-Y)
  so derivation yields a real load".

---

## Common mistakes to avoid

| Mistake | Correct approach |
|---------|-----------------|
| Reading `aieng/src/` to learn capabilities | Call `aieng.agent_readme`; real engine is `aieng-ui/backend` |
| Running code to diagnose the backend | Use MCP tools; if backend down, ask user to start it |
| Including `export_step(...)` in build123d code | Omit exports — the runner adds them |
| `result.export_step(path)` (build123d <0.9 API) | Use `export_step(result, path)`, or just omit |
| `cae.run_solver` without preflight | Call `cae.prepare_solver_run` first |
| Referencing stale artifacts after an edit | `cae.prepare_solver_run` re-verifies the bindings; regenerate the deck, then run |
| Raw face indices instead of `@face:id` | Use pointer IDs from `aieng.agent_context` |
| Judging geometry from one view (iso) only | Inspect all 4 views in the contact sheet (front/side/top/iso) — alignment errors hide in iso |
| Monochrome parts → can't tell which is which | Set `.color = Color(r,g,b)` on each labelled part |
| Building straight to finish without review | After each step, list 3–5 fail-first objections by view + part, then decide next iteration |
| Stacking `Box(...)` for a character/vehicle/product | Switch to Industrial Design Mode — use `loft`/`sweep`/`revolve` + aggressive `fillet` for visible exterior forms |

---

## Environment variables (for MCP server operators)

| Variable | Purpose |
|----------|---------|
| `AIENG_BROWSER` | Browser executable that prints the PDF report (default: the installed Chrome, Edge or Chromium) |
| `AIENG_CADMPEG_CMD` | Path of the cadmpeg executable that reads native CAD parts for `aieng.convert_file` (default: `cadmpeg` on PATH, then `~/.aieng/programs`; tested with 0.7.19) |
| `AIENG_PLATFORM_DATA` | Override the data directory (default `aieng-ui/data`) |
| `AIENG_BACKEND_URL` | When set, forward tool calls to the running backend for live UI |
| `AIENG_MCP_MANAGED_APPROVAL` | Set to `1` to route approval-gated external MCP calls through the workbench backend approval card; unavailable approval fails safe. When no approval surface (viewer) is connected, gated calls **fail fast** with `code: approval_surface_unavailable` instead of blocking to the approval timeout |
| `AIENG_MCP_APPROVAL_MODE` | Set to `elicit` (or run with `--approval-mode elicit`) for **headless approval**: gated mutations are approved via **MCP client elicitation** — the server asks the connecting CLI/IDE agent to prompt the human, so **no workbench viewer is required**. If the client does not support elicitation there is no surface, and the gated tool **fails safe** (`behavior: deny`, `code: approval_surface_unavailable`) — it never runs silently. Broker modes (`AIENG_MCP_MANAGED_APPROVAL` / agentic) take precedence when both are set |
| `AIENG_MCP_MAX_CONCURRENT_TOOLS` | How many tool bodies may run at once (default `8`). Tool bodies run in worker threads so the server stays answerable during a long CAD or solver call; this caps how many heavy subprocesses a client can start in parallel. Mutations on the SAME project are serialized regardless |
| `AIENG_MCP_BLOCK_APPROVAL_TOOLS` | Set to `1` for inspection-only mode: hard-block **all mutating tools** at the server level — not just approval-gated ones, but also the plan-boundary CAD authoring/edit tools (`cad.execute_build123d`/`edit_parameter`/`replace_part`/`remove_part`/`refine`/`set_reference_image`). Read-only inspection tools still run |
| `AIENG_MCP_EXPERIMENTAL_TOOLS` | Set to `1` (or pass `--experimental-tools`) to list the experimental tools — design-study candidate loop, assembly IR, engineering templates, `ai_preprocessing`. Hidden by default; they stay registered for REST and internal callers |
| `AIENG_MCP_REQUIRE_GUIDES` | Require the relevant `aieng.guide` topic before CAD, CAE, or package-lifecycle tools (default `1`; set `0` to disable) |
| `AIENG_AGENTIC_PERMISSION_TOOL` | Set to `1` only for an agentic session driver that uses the backend approval broker |
| `AIENG_AGENTIC_APPROVAL_TIMEOUT_SECONDS` | Maximum seconds to wait for a workbench approval decision (default `900`) |
| `AIENG_CAD_MAX_MEMORY_MB` | CAD memory cap (default `4096` MB; `0` disables): POSIX address space (`RLIMIT_AS`), Windows Job Object aggregate commit. See `aieng-ui/backend/docs/cad_execution_boundary.md` |
| `AIENG_CAD_MAX_CPU_SECONDS` | POSIX-only CPU-time (`RLIMIT_CPU`) cap for the CAD execution subprocess (default = build timeout + 30s; `0` disables). Hard backstop behind the wall-clock timeout |
| `AIENG_CAD_MAX_FILE_MB` | POSIX-only single-file write-size (`RLIMIT_FSIZE`) cap for the CAD execution subprocess (default `512`; `0` disables) |

**MCP SDK majors.** The server runs on `mcp` 1.x and 2.x from one codebase, so
the dependency is capped only at `<3` and a fresh install takes whichever of the
two is current. The cap is exactly what CI proves: the `MCP SDK 1.x` and
`MCP SDK 2.x` lanes run the whole backend + core suites under one pinned release
of each major, and the packaging smoke keeps a free resolve alongside them as the
canary for a major nobody has ported to. Raise the cap only together with a new
lane — a lane, not a hope. 2.0
renamed `FastMCP` to `MCPServer` and moved every module the server touches —
importing an old path there raises a guidance stub rather than working. That
whole surface is resolved once in `aieng-ui/backend/app/mcp_sdk_compat.py`;
import the SDK through it, never from a versioned path (a test enforces this, so
the next rename stays a one-file change). Two differences reach client code:
2.x wraps tool output in a `CallToolResult` where 1.x returned a bare list of
content blocks, and `ToolAnnotations` fields became snake_case with camelCase
aliases (construction is unchanged; attribute reads move). `FastMCP.get_context()`
is gone — annotate a handler parameter with `Context` and the SDK injects it on
both majors.

Full wiring (Claude Code / Copilot / Codex): `aieng-ui/backend/MCP_SETUP.md`.
CAD execution boundary, threat model, and deployment hardening: `aieng-ui/backend/docs/cad_execution_boundary.md`.
