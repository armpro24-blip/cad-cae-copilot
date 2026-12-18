> **Experimental pre-release.** Follows `v0.1.0-alpha.5` (2026-12-18). The Python
> packages carry version `0.1.0a5`. Advisory and evidence-recording, **not
> engineering-certified**, with no stability guarantee.

## In one line

Send the repository link to your agent and it installs the workbench itself,
and a packaged install can now mesh, solve and show its builds. **Use this
release instead of alpha.5.**

## Install: paste one line into your agent

```text
Install the CAD/CAE Copilot MCP server by following
https://github.com/armpro24-blip/cad-cae-copilot/blob/v0.1.0-alpha.6/INSTALL.md
```

[`INSTALL.md`](https://github.com/armpro24-blip/cad-cae-copilot/blob/v0.1.0-alpha.6/INSTALL.md)
is written for the agent: it runs the MCP server with `uvx` from the Git URL (no
clone), installs CalculiX from conda-forge, checks the result with
`aieng-workbench-mcp --doctor` and registers the server with Claude Code, Codex
or another client. A fresh agent given only that file installed the workbench,
and in a new session the installed server solved a 200 x 20 x 10 mm aluminium
cantilever: **2.305 mm** tip deflection from CalculiX against **2.32 mm** from
beam theory (#606).

The Docker image is retired: the Dockerfile, compose file, smoke CI and GHCR
publishing are removed. Images already on GHCR stay there but are not updated.

## Fixed: every packaged install, the old Docker image included

Rehearsing that install found three defects that only show up outside a
developer checkout (#606):

- **No meshing.** `gmsh` was missing from the `[cad]` / `[full]` extras, so no
  analysis could run. Added.
- **No build picture.** `matplotlib` and `Pillow` were missing, so builds came
  back without their four-view thumbnail. Added.
- **No solver deck.** Eleven functions demanded an `aieng/src` checkout instead
  of the installed package, so deck generation failed. Six more lookups
  (CAE artifact detection, target comparison) silently switched features off
  in the same case. All now use the installed package.

`--doctor` also checks that the mesher and renderer import and that the
CalculiX command resolves, so a broken install names its cause.

**alpha.5 and earlier have these defects; do not pin them.**

## Smaller

70 unreferenced docs, archives and dogfood logs were removed; they remain in
the git history (#606).

## Honesty boundaries (unchanged)

Linear static, modal, buckling and steady-state thermal only: no fatigue,
transient, nonlinear contact or bolt preload, and no loads or restraints on
edges or points. Manufacturability checks are heuristic rules, not
certification. Every output is review material for a qualified engineer.
