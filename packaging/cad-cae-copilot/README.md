# CAD/CAE Copilot

Say what you need. Your agent does the CAD and the simulation.

Ask Claude Code, Codex, Cursor or another MCP agent to build a part or open a STEP file, change a hole or a wall, and check whether the part still holds. It models with [build123d](https://github.com/gumyr/build123d) and simulates with [CalculiX](http://www.calculix.de/) on your computer. You get STEP files and solver results.

![A crank arm is slotted, fails under a rider, and holds again in two versions, one to mill and one to print](https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/main/docs/assets/images/crank.webp)

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), on Windows 0.12.13 or later.

Run this once. It downloads the CAD kernel, the mesher and the solver, then checks them:

```bash
uvx cad-cae-copilot --doctor
```

Add the server to your agent and restart it:

```bash
claude mcp add aieng-workbench --scope user -- uvx cad-cae-copilot
codex mcp add aieng-workbench -- uvx cad-cae-copilot
```

In other clients, add a stdio server with command `uvx` and argument `cad-cae-copilot`.

Then ask:

```text
Model a 200 x 20 x 10 mm aluminium cantilever, fix one end, put 100 N
downwards on the other and tell me the tip deflection.
```

Projects are stored in `~/.aieng-workbench`. A cloud agent may send tool results to its provider.

[Examples, limits and source](https://github.com/armpro24-blip/cad-cae-copilot) · [Report a problem](https://github.com/armpro24-blip/cad-cae-copilot/issues)

<!-- mcp-name: io.github.armpro24-blip/cad-cae-copilot -->
