# `docs/` index

31 files with no index made this directory unreadable to anyone new: a plan
abandoned in May sat beside the contract the runtime enforces today, with
nothing to tell them apart. Two of them still described **FreeCAD as the CAD
backend** — it has been build123d/OCP since the MCP-first cutover, and FreeCAD
now lives under `legacy/`.

**Start here instead:** [`../AGENTS.md`](../AGENTS.md) is the canonical guide for
both agents and humans. [`prompt-guide.md`](prompt-guide.md) is the user-facing
entry: the sentences that drive the workbench.

Every file below is listed. `scripts/check_agent_docs.py` fails when one is
missing from this index or listed but absent, so this page cannot quietly rot
the way the directory it describes did.

---

## Current — describes the system as it is

| Doc | What it covers |
|---|---|
| [architecture/active_paths.md](architecture/active_paths.md) | Current component ownership within the single checkout |
| [exercises.md](exercises.md) | STEP edits, handover and simulation exercises in English and Chinese |
| [prompt-guide.md](prompt-guide.md) | **User entry point** — the sentences that drive the workbench |
| [../INSTALL.md](../INSTALL.md) | Install guide an agent follows from the repository link |
| [aieng-agent-workflow.md](aieng-agent-workflow.md) | The reusable evidence-backed agent workflow |
| [package_contract.md](package_contract.md) | What a `.aieng` package is and guarantees |
| [aieng-package-handoff.md](aieng-package-handoff.md) | Handing a package to someone else |
| [cae-credibility-ladder.md](cae-credibility-ladder.md) | "a file exists" vs "a solver ran" vs "an engineer can rely on it" |
| [cae-deck-assembly-contract.md](cae-deck-assembly-contract.md) | The CalculiX deck-generation boundary |
| [cad-cae-value-demo.md](cad-cae-value-demo.md) | The canonical reproducible value demo (#368) |
| [demo-vertical-cae-workflow.md](demo-vertical-cae-workflow.md) | End-to-end agent-run CAE lifecycle demo |
| [canonical_engineering_scenarios.md](canonical_engineering_scenarios.md) | The adoption-first scenario catalog |
| [parametric-edit-governance.md](parametric-edit-governance.md) | CAD edits as reviewable engineering changes |
| [cad_execution_boundary.md](cad_execution_boundary.md) | What runs locally, and the execution sandbox |
| [adapter_capability_preflight_contract.md](adapter_capability_preflight_contract.md) | How local tool availability is reported before a run |
| [runtime_and_agents.md](runtime_and_agents.md) | Runtime lifecycle, REST API, event model, approval gates |
| [phase1_authoring_pipeline.md](phase1_authoring_pipeline.md) | The `.aieng` authoring pipeline |
| [project-timeline.md](project-timeline.md) | The workbench's read-only project timeline panel |
| [review-handoff-workflow.md](review-handoff-workflow.md) | Local-first review handoff |
| [workbench_ui_comfort_benchmark.md](workbench_ui_comfort_benchmark.md) | The product UX benchmark the UI is held to |
| [next-direction.md](next-direction.md) | **Current direction (2026-12)**: a traceable, reviewable CAD↔CAE record plus cheaper execution, revised after the trap benchmarks; trim what is off it; tracked in #579 |
| [competitive-landscape.md](competitive-landscape.md) | Comparison with open-source and commercial agent CAD/CAE tools (2026-12-15): where we lead, what is missing, which path to take |
| [three-view.md](three-view.md) | Generate three views and rebuild simple dimensioned DXF drawings as editable models and STEP |
| [software_handoff_research.md](software_handoff_research.md) | Exporting to other CAD/CAE programs (2026-12-31): which converters were tested, the MYSTRAN comparison, and what Ansys documents about importing these files |
| [roadmap.md](roadmap.md) | Workspace phase history; former repository paths are historical |
| [peer-research-and-feedback-efficiency-2026-11-05.md](peer-research-and-feedback-efficiency-2026-11-05.md) | Peer research (CADSmith, CalculiX-feedback CAD agents, Anthropic tool guidance) and the follow-up: compact responses keep the 4-view image and drop the feature graph, unindented MCP JSON, acceptance verdict on extraction — measured −28 % tool-result text, images now reach the agent |
| [agent-adaptation-ab-2026-11-05.md](agent-adaptation-ab-2026-11-05.md) | Measured (headless Claude Code A/B): the gated cad/cae reads cut from ~26k to ~3.5k tokens with no loss in task success; fixed writing tools labelled read-only, which current agents ran in parallel and which corrupted a package |
| [naive-baseline-comparison-2026-09-07.md](naive-baseline-comparison-2026-09-07.md) | Measured: the workbench vs. plain build123d + gmsh + ccx on the same task — same numbers, 3.3x slower, and the injected stale-deck failure caught only by the workbench |

## Historical

Superseded plans, audits and dogfood logs were removed in the 2026-12 cleanup
(#579); they remain in the git history.

## Removed

- **`cad_adapter_strategy.md`** — deleted rather than marked. It stated that
  "FreeCAD is the first and currently only connected CAD backend", which is not
  a stale emphasis but a false statement about the runtime, and
  `aieng-ui/README.md` pointed newcomers at it as the guide to *adding a CAD
  backend*. The provider boundary that does exist is described in
  [`../AGENTS.md`](../AGENTS.md) (Workspace layout, and the CAD execution
  sections).
