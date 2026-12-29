# Hand off an .aieng project

**Might your colleague need to undo the last edit?** Keep a copy of the
`.aieng` file before editing and send both versions, clearly labeled.
Undo, redo and snapshots stay in the local workbench project. Open the
earlier copy in a separate project to recover that version. The original
STEP inside the package may predate several edits.

**Starting from two STEP files?** Try the [window plate review](../scripts/bench/agent_ab/step_handover/window_plate/README.md). Compare geometry and preview the proposed loads in separate projects before authorizing a solve.

**Need to inspect a previous solve?** Send a project that contains the runs and
a short decision note. The [transfer fork example](../scripts/bench/agent_ab/transfer_fork/DECISION.md)
links the editable project and identifies the governing tip across three runs.
Follow the full-project steps below.

**Need to check one multi-load run on another machine?** [Send the saved
check](#repeat-a-saved-multi-load-check) with its retained solver files. The
default export carries the STEP geometry and check conditions alone.

## Check a local run before sharing

In the original project, ask your agent:

> Inspect the latest matching multi-load trial or replay without solving.
> Compare each face against its limit. Report the STEP fingerprint, actual
> trial settings, run ID, element count, warnings and retained file hashes.
> Tell me which evidence the recipient can verify from the package alone.

Use `cae_preview_recipe` with `solver_budget=0` and the project ID alone.
A saved recipe takes priority. If none exists, the preview can inspect a
matching unsaved trial. Look under `previous_trial` or `previous_replay`:

- **`field_check.status = matched`:** Include `files`, `element_count` and
  `warnings` from that check in the note. The retained files agree with the
  local record. Mesh convergence and run provenance need separate evidence.
- **`mismatch`:** Withhold the result and recover the original files.
- **No field check:** Treat any listed numbers as reported history.

The default export leaves these files behind. If you also receive
authorized copies of the input deck, displacement field and force table,
compare the byte count and SHA-256 of each retained file with the note.
A changed header or line ending changes the fingerprint. Ask for the
original or a documented conversion before relying on the copy.

## Share a mesh comparison without solving again

If you ran trials on an imported plan, send the unchanged package and a separate note.
Ask the agent in the original project:

> Compare the recent mesh trials without solving. Write one page with the STEP
> fingerprint, material, restraints, forces and each face limit. Keep the recorded
> precision. List completed and blocked attempts separately. Include the mesh
> targets, element counts, solver input fingerprints and unresolved warnings.
> Explain whether the decision changed and what still needs checking.

Use `cae_preview_recipe` with `imported=true` and `solver_budget=0`.
The `mesh_sensitivity` summary checks the latest three local attempts when available.
It also includes earlier consecutive trials with the same STEP, tools and setup
except for mesh size. If `earlier_events_excluded` is true, report that the
comparison covers part of the local history.
It requires comparable budgeted trials at two or more completed mesh targets.
If the summary is missing, request the original evidence. A solver slot count
alone cannot tell you which attempts finished.

For a multi-load trial, `deck_sha256` identifies the UTF-8 input text before
the solver file is written. On Windows, convert CRLF to LF before checking
that text against the fingerprint. For STEP, hash the original bytes.

**Receiver:** Follow step 3 below. Check each limit even when the STEP matches.
Treat the note as reported history until you verify the inputs and result fields.

## Repeat a saved multi-load check

1. **Sender:** Start with a geometry-only OCC STEP import and a saved multi-load check.
   For a generated model, use the two-STEP route above.
   Ask your agent to preview the saved check and export a copy.
   The agent calls `cae_preview_recipe` with the project ID and
   `solver_budget=1`, omitting the draft. The preview uses zero solves.
   If present, `previous_trial` reports unverified local history. Review
   the current bindings and STEP metadata before approving `cae_export_recipe`.

   **To include one run**, first inspect the saved check with `solver_budget=0`.
   Choose a matching trial or replay with `field_check.status = matched`.
   Supply its `run_id` as `evidence_run_id` on the approved export. The run
   must have used `retain_results=true`. Portable fields require explicit node
   lists in the deck. Review the input deck, displacement
   field and force table before sharing. Solver headers can identify people,
   computers and directories.
2. **Send the exported copy unchanged.** Alongside it, give the recipient
   the STEP SHA-256 from the preview, the changed dimensions, material,
   restraints, simultaneous forces, mesh target and each measured value
   against its limit. Include any unresolved warnings. Adding a report
   inside the lightweight archive prevents the strict import check.
3. **Receiver:** Open the copy in a fresh project. Ask your agent:

   > Preview the imported check without solving. Compare the STEP fingerprint,
   > dimensions, material, support, load faces, forces and limits with my note.
   > Stop if anything differs or is missing.

   The agent uses `cae_preview_recipe` with `imported=true` and
   `solver_budget=0`, omitting `total_solver_budget`. This inspection requires
   no solver installation and returns no execution token.

   If the sender included a run, ask the agent to read `imported_evidence`.
   Compare the run ID and file fingerprints with the sender’s note. Require
   a matched field check before quoting the peaks and reactions. A match
   establishes consistency with the archived files. The source of those files
   and mesh convergence still need separate evidence.
4. **To reproduce the decision**, preview the reviewed conditions as an
   explicit local draft with `solver_budget=1`. Authorize one trial if the bindings match.
   Check the applied loads and reactions, then compare each face separately.
   A repeated value on one mesh does not establish convergence.

## Send a full project

1. Open the project in the Workbench. Read the three verdicts in the status bar
   ("Did it solve?", "Can it be trusted?", "Does it pass?") and open the Checks
   tab.
2. Confirm with `aieng.inspect_package` that the package has the expected geometry,
   CAE setup, result, provenance, claim-boundary, and handoff-summary members.
3. If review context is needed, choose "Evidence packet" under "Export" in the Workbench
   header, next to Report. It writes the review support packet into the package
   under `reports/review_support/`, so do this before you share the package. See
   the [review handoff workflow](review-handoff-workflow.md).
4. Share the project `.aieng` package.
5. Add a short note that package evidence is advisory until a reviewer confirms
   the relevant artifacts.

## Receive a full project

1. Open the `.aieng` package in the Workbench or connect an MCP-capable agent to
   the backend.
2. Ask the agent to inspect package evidence before proposing CAD or CAE work.
3. Verify these package members first when present:
   - `manifest.json`
   - `geometry/topology_map.json`
   - `graph/feature_graph.json`
   - `simulation/setup.yaml`
   - `simulation/cae_mapping.json`
   - `results/evidence_index.json`
   - `results/result_summary.json`
   - `results/computed_metrics.json`
   - `provenance/tool_trace.json`
   - `validation/evidence_report.json`
   - `ai/claim_map.json`
   - `README_FOR_AI.md`
   - `ai/summary.md`
4. Treat missing, stale, or unsupported evidence as a blocker for claims, not as
   permission to infer the missing result.
5. Use the existing approval gates for CAD mutation, package mutation, solver
   execution, and claim advancement.

## Safe Agent Prompt

```text
Use the aieng-workbench MCP tools to inspect this .aieng package before making
CAD or CAE claims. Start with the package context and evidence members:
manifest, geometry/topology, feature graph, CAE setup, result evidence,
computed metrics, provenance, validation/evidence reports, and claim map.

Summarize what evidence exists, what is missing, what appears stale, and which
claims are unsupported. Do not mutate CAD, mutate the package, run solver tools,
or advance engineering claims unless AIENG approval gates explicitly allow it.
Report only evidence-backed facts and call out missing evidence.
```

## Honesty Boundary

- Package completeness is not certification.
- A solver preflight is not solver execution.
- A synthetic or fallback field is not real solver evidence.
- A result artifact is evidence, not automatic claim advancement.
- A handoff summary is derived context; structured package members remain the
  source to inspect.

## Verification

For a handoff demo, the receiver should be able to answer:

- What geometry evidence is inside the package?
- Is CAE setup present, and which required inputs are missing?
- Are solver result artifacts present, and are they real or fallback evidence?
- Which claims cite evidence, and which claims remain unadvanced?
- Which next action is safe under the current approval and evidence state?
