# aieng-agent-skills

Agent behavior skills for the `.aieng` ecosystem. These are SKILL.md-based behavior contracts that tell an AI agent how to use the `.aieng` CLI and packages correctly. They are not execution code, not backends, and not part of the `aieng` runtime package.

## Directory structure

```text
skills/
  README.md                    — skill index and handoff notes
  engineering_skill_contracts.json
                               — machine-readable CAD/CAE loop contracts
  aieng-cad-authoring/         — Phase 1 create-new CAD authoring skill
    SKILL.md
    agents/openai.yaml
    references/
      workflow.md
      decision-policy.md
      clarification-policy.md
      modeling-plan-rules.md
      evidence-claim-policy.md
      backend-policy.md
      failure-recovery.md
      output-format.md
```

## Related components in this checkout

- `aieng/` — `.aieng` package format, schemas, and CLI.
- `aieng-ui/backend/` — active workbench runtime and MCP server.
- `legacy/aieng-freecad-mcp/` — retained FreeCAD adapter, not the default runtime.

These are directories in `cad-cae-copilot`, not separate clone or sync targets.
Skills live here as agent-facing contracts, separate from runtime Python code;
each skill carries its own version.

See `skills/README.md` for full per-skill handoff notes.
