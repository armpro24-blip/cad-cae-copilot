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
| [prompt-guide.md](prompt-guide.md) | **User entry point** — the sentences that drive the workbench |
| [one-prompt-agent-setup.md](one-prompt-agent-setup.md) | Copy-paste prompt to bring an MCP-capable agent up |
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
| [roadmap.md](roadmap.md) | Workspace phase history; former repository paths are historical |
| [peer-research-and-feedback-efficiency-2026-11-05.md](peer-research-and-feedback-efficiency-2026-11-05.md) | Peer research (CADSmith, CalculiX-feedback CAD agents, Anthropic tool guidance) and the follow-up: compact responses keep the 4-view image and drop the feature graph, unindented MCP JSON, acceptance verdict on extraction — measured −28 % tool-result text, images now reach the agent |
| [agent-adaptation-ab-2026-11-05.md](agent-adaptation-ab-2026-11-05.md) | Measured (headless Claude Code A/B): the gated cad/cae reads cut from ~26k to ~3.5k tokens with no loss in task success; fixed writing tools labelled read-only, which current agents ran in parallel and which corrupted a package |
| [naive-baseline-comparison-2026-09-07.md](naive-baseline-comparison-2026-09-07.md) | Measured: the workbench vs. plain build123d + gmsh + ccx on the same task — same numbers, 3.3x slower, and the injected stale-deck failure caught only by the workbench |

## Historical — in `_archive/`, kept for context, do not build from

Each carries a banner at the top saying so. They record what was intended at a
point in time; where they disagree with `AGENTS.md`, `AGENTS.md` is right.

| Doc | Why it is historical |
|---|---|
| [system_architecture.md](_archive/system_architecture.md) | Former multi-repository FreeCAD architecture; current ownership is in [Active Paths](architecture/active_paths.md) |
| [repo_boundaries.md](_archive/repo_boundaries.md) | Former repository coupling and FreeCAD bridge; components now share one checkout |
| [freecad-action-agent-mvp.md](_archive/freecad-action-agent-mvp.md) | The FreeCAD action agent and its Pilot Console; both removed in the MCP-first cutover |
| [copilot_direction_curated_plan.md](_archive/copilot_direction_curated_plan.md) | 2026-05-19 execution plan, written around the old UI |
| [strategic_analysis_aieng_copilot_2026.md](_archive/strategic_analysis_aieng_copilot_2026.md) | 2026-05-19 strategy assessment |
| [text-to-cad-learning-roadmap.md](_archive/text-to-cad-learning-roadmap.md) | A contributor learning path, last updated 2026-05-27 |
| [phase-32-roadmap-recommendation.md](_archive/phase-32-roadmap-recommendation.md) | Superseded; the recommendation was acted on |
| [new_features_summary.md](_archive/new_features_summary.md) | A dated capability snapshot (2026-06) |
| [ui-ux-audit-workbench.md](_archive/ui-ux-audit-workbench.md) | A dated UI audit (2026-07-01) |
| [mcp-first-vscode-workflow.md](_archive/mcp-first-vscode-workflow.md) | The VS Code extension path; the extension was removed in the 2026-12 trim (#579) |
| [vscode_web_product_workflow_guard.md](_archive/vscode_web_product_workflow_guard.md) | Dogfood checklist for the removed VS Code extension (#425) |
| [CHANGELOG_DEVELOPMENT.md](_archive/CHANGELOG_DEVELOPMENT.md) | Changelog of one 5-phase development cycle (2026-06) |

## Removed

- **`cad_adapter_strategy.md`** — deleted rather than marked. It stated that
  "FreeCAD is the first and currently only connected CAD backend", which is not
  a stale emphasis but a false statement about the runtime, and
  `aieng-ui/README.md` pointed newcomers at it as the guide to *adding a CAD
  backend*. The provider boundary that does exist is described in
  [`../AGENTS.md`](../AGENTS.md) (Workspace layout, and the CAD execution
  sections).
