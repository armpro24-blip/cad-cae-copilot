# Connecting Claude Code (or any MCP client) to the aieng workbench

This backend exposes its runtime tool registry as an **MCP server** so external
agents can drive the workbench using their own harness — no need to reimplement
the LLM tool-calling loop or context management.

> **New to the workbench?** Call `aieng.agent_readme` for the quickstart, then
> `aieng.guide` with `{"topic":"cad"}` or `{"topic":"cae"}` before using that
> tool family. For the full [canonical guide](../../AGENTS.md), request
> `aieng.agent_readme` with `{"detail":"full"}` and follow its pagination.
> Use the actual tool names your client shows (often `aieng_agent_readme` and `aieng_guide`).
>
> **Just want to use it?** You do not need any of that. See
> [`docs/prompt-guide.md`](../../docs/prompt-guide.md) for the plain sentences to
> type — model a part, check it, resize it, run a static analysis, optimize the
> sizing. AGENTS.md is for the agent; the prompt guide is for you.

## What gets exposed

Every tool registered via `runtime.register_tool()` is surfaced. That includes:

- `aieng.inspect_package` / `aieng.agent_context` — read-only project inspection
- `aieng.convert`, `aieng.validate`, `aieng.refresh_semantics`
- `cae.apply_setup_patch`, `cae.prepare_solver_run`, `cae.generate_solver_input`
- `cae.run_solver` ⚠️ approval-gated
- `cae.extract_solver_results`, `cae.extract_field_regions`
- `postprocess.generate_computed_metrics`, `postprocess.refresh_cae_summary`
- `report.generate` returns the report path and a summary. For [named STEP cases](../../scripts/bench/agent_ab/step_handover/package_audit/README.md#read-the-decision-in-the-engineering-report), inspect `summary.step_load_cases` for the governing loads and evidence gaps. A successful export alone says nothing about design acceptance.
- `cad.edit_parameter` — executes inside an explicitly approved modeling plan
- …and the remaining runtime tools listed by `python -c "from app import runtime; from app.app_factory import create_app; create_app(); print('\n'.join(runtime.registered_tool_names()))"`.

Tools listed in `app/runtime_tool_schemas.py:TOOL_SCHEMAS` carry curated JSON
schemas so the agent constructs valid calls on the first try. Other tools fall
back to a permissive `{"type": "object"}` schema.

## Connect your agent in 5 minutes

### Supported tiers

An agent doing the install should follow [INSTALL.md](../../INSTALL.md), which
wraps tier 1 below with CalculiX and client registration.

Choose one tier:

1. **Local-install MCP tools** - no separate backend; `aieng.open_workbench` serves
   the browser workbench from the MCP server while the session lasts. The MCP server runs
   in-process and stores projects under a local data directory. This is the
   lowest-friction BYO-agent path.
2. **Full backend + live viewer** - run the FastAPI backend/viewer and point the
   MCP server at it with `AIENG_BACKEND_URL` or `--backend-url`. This preserves
   live project mirroring and workbench-managed approval cards.

Headless run directly from this Git repository without cloning it first —
**this is the install path** (pinned to the published release tag). PyPI
publication is **not planned**, so a bare `uvx aieng-workbench-mcp` does not
resolve; the name is also unregistered on PyPI, so do not install it from
there:

```bash
uvx \
  --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng-ui/backend" \
  --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng" \
  aieng-workbench-mcp \
  --approval-mode client \
  --data-dir ~/.aieng-workbench
```

(Drop the `@v0.1.0-alpha.6` pins to track `main` instead.)

Use `--approval-mode block` for planning/inspection-only sessions where no
approval-gated CAD/package/solver mutation may execute. Use `--approval-mode
managed --backend-url http://127.0.0.1:8000` only when the backend/viewer is
running and should own approval.

Use `--approval-mode elicit` for **headless** sessions with no workbench viewer:
gated mutations are approved via **MCP client elicitation**, so the connecting
CLI/IDE agent prompts the human directly. If the client does not support
elicitation there is no approval surface and the gated tool **fails safe**
(`behavior: deny`, `code: approval_surface_unavailable`) — it is never executed
silently. This is the BYO-agent path that does not depend on the web UI.

## "Is everything wired?" — the doctor command

First-time setup juggles agent + MCP config + conda + backend. Run a one-shot
diagnostic from your project root:

```bash
aieng-workbench-mcp --doctor                                   # headless
aieng-workbench-mcp --doctor --backend-url http://127.0.0.1:8000  # with live viewer
```

It checks, with actionable fix hints, that (1) an MCP config in the current
directory (`.mcp.json`, `.vscode/mcp.json`, `.cursor/mcp.json`,
`.codex/config.toml`) references `aieng-workbench`; (2) the backend `/api/health`
is reachable when a URL is given (skipped in headless mode); and (3) the server
exposes a non-empty tool set. It prints an `OK` / `WARN` / `FAIL` report and exits
non-zero on a failing check, so it doubles as a CI/setup smoke check.

The install extras are intentionally explicit:

| Install form | Capability |
|---|---|
| `aieng-workbench-mcp` | MCP server, prompts/resources, project inspection/setup paths when `aieng-format` is installed. |
| `aieng-workbench-mcp[cad]` | Adds build123d, bd_warehouse and CadQuery/OCP for real CAD execution, the gmsh mesher for CAE, and matplotlib/Pillow for the build thumbnail. |
| `aieng-workbench-mcp[llm]` | Adds Anthropic/OpenAI SDKs for compatibility endpoints. BYO MCP agents do not need this. |
| `aieng-workbench-mcp[full]` | CAD + LLM extras; closest to the local backend environment. |

**MCP SDK version.** The server runs on both `mcp` 1.x and 2.x, so the
dependency is capped only at `<3` (`mcp>=1.25.0,<3`) and a fresh install picks up
whichever of the two is current. CI runs the whole suite under one pinned release
of each major (the `MCP SDK 1.x` / `MCP SDK 2.x` lanes), which is why the cap sits
where it does; the packaging smoke resolves `mcp` freely alongside them as the
canary for a new major. 2.0 renamed `FastMCP` to `MCPServer` and moved every module the server
touches; that whole surface is resolved once in
[`app/mcp_sdk_compat.py`](app/mcp_sdk_compat.py) — import the SDK through it
rather than from a versioned path, and a future rename stays a one-file change.
Two behavioural differences matter if you write client code against this server:
2.x wraps tool output in a `CallToolResult` (1.x returned a bare list of content
blocks), and its `ToolAnnotations` fields are snake_case with camelCase aliases.
The legacy FreeCAD adapter under `legacy/` stays pinned to `mcp<2`.

PyPI publication is not planned, so the per-client snippets below use the Git
`uvx --from ... --with ...` no-clone form pinned to the published release tag —
that is the supported form, not a placeholder. If dependency resolution for native CAD wheels fails on your
platform, retry with `uvx --python 3.12` (the CAD kernel ships wheels for
Python 3.10-3.12).

### pip install into a virtual environment

Without `uvx`, install both packages at the release tag into a fresh Python
3.11 virtual environment (CalculiX is a separate executable):

```bash
python -m pip install "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng" "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng-ui/backend"
```

### Claude Code snippets

Headless no-clone install (from the published release tag):

```json
{
  "mcpServers": {
    "aieng-workbench": {
      "command": "uvx",
      "args": [
        "--from", "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng-ui/backend",
        "--with", "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng",
        "aieng-workbench-mcp",
        "--approval-mode", "client",
        "--data-dir", "~/.aieng-workbench"
      ]
    }
  }
}
```

Full backend + viewer from a repository checkout:

```json
{
  "mcpServers": {
    "aieng-workbench": {
      "command": "conda",
      "args": ["run", "-n", "aieng311", "--no-capture-output", "python", "-m", "aieng_workbench_mcp"],
      "cwd": "aieng-ui/backend",
      "env": {
        "AIENG_BACKEND_URL": "http://127.0.0.1:8000",
        "AIENG_MCP_MANAGED_APPROVAL": "1"
      }
    }
  }
}
```

### OpenAI Codex snippet

For a standalone installation outside this checkout, add to `~/.codex/config.toml`:

```toml
[mcp_servers.aieng-workbench]
command = "uvx"
args = [
  "--from", "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng-ui/backend",
  "--with", "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng",
  "aieng-workbench-mcp",
  "--approval-mode", "client",
  "--compact-tool-surface",
  "--data-dir", "~/.aieng-workbench",
]
```

For a local checkout with the live viewer:

```toml
[mcp_servers.aieng-workbench]
command = "conda"
args = [
  "run", "-n", "aieng311", "--no-capture-output", "python", "-m", "aieng_workbench_mcp",
  "--approval-mode", "client",
]
cwd = "<absolute-path-to-clone>/aieng-ui/backend"

[mcp_servers.aieng-workbench.env]
AIENG_BACKEND_URL = "http://127.0.0.1:8000"
AIENG_MCP_MANAGED_APPROVAL = "1"
```

### Cursor / VS Code MCP-compatible snippet

Use `.vscode/mcp.json` style configuration:

```json
{
  "servers": {
    "aieng-workbench": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "--from", "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng-ui/backend",
        "--with", "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git@v0.1.0-alpha.6#subdirectory=aieng",
        "aieng-workbench-mcp",
        "--approval-mode", "client",
        "--compact-tool-surface",
        "--data-dir", "~/.aieng-workbench"
      ]
    }
  }
}
```

### Experimental tools (hidden by default)

The workbench registers 108 tools and lists 86 by default. CI limits the default
list to 150,000 JSON characters. Experimental tools such as the design-study
candidate loop, assembly IR, engineering templates and `ai_preprocessing` stay
registered for REST callers, the UI and tools that call them internally.
Pass `--experimental-tools` (or set
`AIENG_MCP_EXPERIMENTAL_TOOLS=1`) to list them. The set is
`EXPERIMENTAL_MCP_TOOLS` in `app/mcp_tool_surface.py`.

### Compact tool surface

Some MCP clients (notably Cursor and Codex) advertise a limited active-tool
budget and produce cleaner results with a smaller, curated surface. Pass `--compact-tool-surface` (or set
`AIENG_MCP_COMPACT_SURFACE=1`) to expose the 39 high-frequency tools for
onboarding, CAD authoring, CAE setup/solver, and materials lookup. The full
surface remains the default for clients that can handle it (e.g. Claude Code).

When the server runs with `--http` (see below), clients that support it can
connect over HTTP/SSE:

```json
{
  "servers": {
    "aieng-workbench": {
      "type": "sse",
      "url": "http://localhost:8765/sse"
    }
  }
}
```

### Local wheel install

Packages built from this revision bundle the root guide; users do not need to
copy it into their project. Previously built wheels and tagged installs do not
change when these instructions change. To verify the installation, connect from
outside the checkout and request the quickstart and both topics above. Each
should return nonempty guide content, not a missing-file message. If the server
returns `guide_unavailable`, check which server/environment the client launched,
install a build containing the guide there, restart it, and retry. Leave the
guide requirement enabled. This check needs neither a CAD model nor CalculiX.

The same wheels CI builds, installed into a clean venv from a local checkout —
useful for verifying the packaged form before tagging a release:

```bash
cd aieng && python -m build
cd ../aieng-ui/backend && python -m build

python -m venv /tmp/mcp-smoke-venv
/tmp/mcp-smoke-venv/bin/pip install \
  ../../aieng/dist/aieng_format-0.1.0a5-py3-none-any.whl \
  ./dist/aieng_workbench_mcp-0.1.0a5-py3-none-any.whl
/tmp/mcp-smoke-venv/bin/aieng-workbench-mcp-smoke
```

On Windows use `\tmp\mcp-smoke-venv\Scripts\python.exe` and `\Scripts\aieng-workbench-mcp-smoke.exe`.

### Smoke checks

CI-safe packaged smoke (stubbed CAD, no model/API/cloud dependency):

```bash
cd aieng-ui/backend
python -m aieng_workbench_mcp.smoke
```

Installed form:

```bash
aieng-workbench-mcp-smoke
```

Manual real-CAD verification on a machine with `build123d`/OCP available:

```bash
python -m aieng_workbench_mcp.smoke --real-cad --data-dir ~/.aieng-workbench-smoke
```

Expected: the smoke reads an onboarding prompt/resource, creates a project,
executes a simple bracket build path (stubbed by default, real with
`--real-cad`), and proves hard-block approval mode returns
`code="approval_blocked"` before dispatch.

### Honesty boundaries

- AIENG Workbench is not production-certified CAD/CAE software.
- Solver execution must be evidenced by `cae.run_solver` output and result
  artifacts; prompts/resources cannot make solver claims true.
- Approval applies only to tools registered with `requires_approval=true`.
- `AIENG_MCP_BLOCK_APPROVAL_TOOLS=1` (a.k.a. `--approval-mode block`) is the
  server-enforced inspection-only mode: it hard-blocks **every mutating tool**,
  not only approval-gated ones. That includes the plan-boundary CAD
  authoring/edit tools (`cad.execute_build123d`, `cad.edit_parameter`,
  `cad.replace_part`, `cad.remove_part`, `cad.refine`, `cad.set_reference_image`),
  which are `requires_approval=false` because approval moved to the modeling-plan
  boundary. Read-only inspection tools still run; blocked calls return
  `code: approval_blocked`.
- `AIENG_MCP_MANAGED_APPROVAL=1` requires a reachable backend/viewer; if the
  approval broker is unavailable, gated calls fail safe. The bridge pre-flights
  the approval surface, so when no viewer is connected to approve, the gated
  call **fails fast** with `code: approval_surface_unavailable` (and a hint to
  open the workbench UI or use `--approval-mode client|block`) instead of
  blocking to `AIENG_AGENTIC_APPROVAL_TIMEOUT_SECONDS`.
- Soft discipline such as industrial-design review, face-pointer hygiene, and
  4-view visual inspection is advisory. External agent prose is not fully
  controlled by the workbench.

### Keeping the tool registry fresh

The MCP server builds its tool registry **once at process start**. After you
pull backend changes that add or modify tools, **restart the MCP server** —
a long-lived session keeps serving the old set (new tools invisible, changed
descriptions stale) with no other signal.

To check what a running server actually exposes, read its **registry identity**:
`aieng.agent_readme` returns a `registry` block (`tool_count` + `registry_hash`),
and `GET /api/health` returns the same `registry_hash`. The hash changes whenever
a tool is added/removed or its description / approval flag / input schema changes,
so a mismatch against a freshly-started server means the session is stale —
restart it.

### Version surface and compatibility contract

`aieng.agent_readme` also returns a `version_surface` block describing the three
external-agent surfaces:

- `mcp_tool_surface` — tool names + input schemas.
- `artifact_schemas` — `.aieng` package / runtime artifact JSON schemas.
- `skill_prompts` — agent skill instructions.

Each surface carries a `version`, `policy`, and `sha256` hash. During alpha the
policy is `unstable`: breaking changes are allowed, but the hash changes whenever
the surface changes, so a connecting agent can detect drift instead of silently
breaking. See [`aieng/docs/version_contract.md`](../../aieng/docs/version_contract.md)
for the full contract and how to regenerate `aieng/src/aieng/schemas/version_surface.json`
after changes.

### Installing CalculiX

**Running the CalculiX solver from a separate conda env (Windows).**
Installing `calculix` directly into `aieng311` downgrades OpenSSL and breaks SSL.
Create a dedicated env:

```powershell
conda create -n calculix-env -c conda-forge calculix
```

**That is normally all you need — `AIENG_CCX_CMD` is optional.** The backend
auto-discovers a `ccx` inside a sibling conda env and builds the `conda run`
launcher itself (on Windows it rewrites the launcher to an absolute path so the
solver works no matter which shell started the backend). Set the variable only
to override the discovered binary:

```text
AIENG_CCX_CMD="conda run -n calculix-env ccx"
```

The command is parsed with `shlex.split` and invoked with `shell=False`.
On Linux/macOS, auto-discovery also applies; a `ccx` already on PATH works
without any variable.
Set `AIENG_MCP_BLOCK_APPROVAL_TOOLS=1` for planning/inspection-only sessions.

### A faster solver on Windows (optional)

The conda and `cad-ccx` builds factor the matrix on one CPU core. The CalculiX site
links a Windows build that includes Intel's PARDISO, which uses several cores. On a
24-core computer, one static analysis with about 69,000 nodes gave:

| Solver | Solve time |
|---|---|
| conda, 2.23 | 18.1 s |
| CalculiX site, 2.24, 4 threads | 4.4 s |
| CalculiX site, 2.24, 8 threads | 3.9 s |

Displacements were identical and stresses agreed to about 3 parts in 10^12.
Repeated runs with several threads can differ in the last digits.

1. Download `calculix_2.24_4win.zip` from <https://www.dhondt.de/> and copy
   `ccx_i8.exe` into a folder of its own, such as `C:\calculix-2.24`. The file is
   not digitally signed, so scan it first.
2. Create the `calculix-env` environment shown above if you do not have it. It
   supplies the Intel MKL library that `ccx_i8.exe` needs.
3. Save this as `ccx.cmd` beside `ccx_i8.exe`, with the path of your `calculix-env`:

   ```bat
   @echo off
   setlocal
   set "PATH=C:\path\to\envs\calculix-env\Library\bin;%PATH%"
   set "MKL_INTERFACE_LAYER=ILP64"
   set "MKL_THREADING_LAYER=INTEL"
   if not defined OMP_NUM_THREADS set "OMP_NUM_THREADS=8"
   "%~dp0ccx_i8.exe" %*
   exit /b %ERRORLEVEL%
   ```

4. Point the workbench at it, then restart the agent client and the backend:

   ```powershell
   [Environment]::SetEnvironmentVariable("AIENG_CCX_CMD", "C:\calculix-2.24\ccx.cmd", "User")
   ```

To go back, set the variable to `$null` the same way and restart again.

### stdio (default; what Claude Code expects)

```powershell
# from aieng-ui/backend/
python -m aieng_workbench_mcp
```

The process talks JSON-RPC over stdin/stdout. **Do not** run it in an
interactive shell expecting to type into it — Claude Code spawns it as a
subprocess and pipes the protocol frames itself.

Logs go to stderr only (stdout is the protocol wire).

### HTTP / SSE (for debugging or multi-client setups)

```powershell
python -m aieng_workbench_mcp --http --port 8765
```

Then point an MCP HTTP client at `http://127.0.0.1:8765/sse`.

## Wiring into Claude Code

A project-scoped config is already committed to this repo (`.mcp.json` for Claude
Code, `.vscode/mcp.json` for VS Code/Copilot), so a fresh clone needs no manual
wiring **if you have a conda env named `aieng311`** with build123d installed. It uses
`conda run` so it stays portable — no hard-coded username or install path:

```json
{
  "mcpServers": {
    "aieng-workbench": {
      "command": "conda",
      "args": ["run", "-n", "aieng311", "--no-capture-output", "python", "-m", "app.mcp_server"],
      "cwd": "aieng-ui/backend",
      "env": {
        "AIENG_BACKEND_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

> **Why `conda run -n aieng311`:** MCP clients launch the server as a subprocess
> without activating any environment, so a bare `python` would pick up whatever is
> on PATH (often a system Python *without* build123d → `cad.execute_build123d`
> returns `build123d_unavailable`). `conda run -n aieng311` always resolves the right
> interpreter regardless of machine. `--no-capture-output` is required so conda does
> not buffer the stdio JSON-RPC stream.
>
> **If your env has a different name** (or you don't use conda), either rename your
> env to `aieng311`, edit the `-n aieng311` argument, or point `command` directly at
> that interpreter, e.g. `"command": "C:\\path\\to\\envs\\myenv\\python.exe", "args": ["-m", "app.mcp_server"]`.

> **`AIENG_BACKEND_URL` (live UI):** when set, the MCP server forwards every tool
> call to the *running* FastAPI backend's `/api/agent/invoke-tool` endpoint
> instead of executing in-process. This lets the React workbench show **live
> agent activity**. CAD builds stream progress, `project_changed` refreshes
> project metadata, and `viewer_asset_changed` refreshes the GLB/STL viewer URL
> with a cache-busting version token. The UI live-activity status may show
> `Live`, `Reconnecting`, or `Polling`; during stream failure the frontend polls
> the selected project until SSE reconnects. If the backend is down, the MCP server
> falls back to in-process execution (no live UI, but the call still works).
> Omit this var only for headless use where the UI does not need to track agent
> actions.

### macOS / Linux

Same `conda run` form (paths use forward slashes; the committed config already works
from a clone):

```json
{
  "mcpServers": {
    "aieng-workbench": {
      "command": "conda",
      "args": ["run", "-n", "aieng311", "--no-capture-output", "python", "-m", "app.mcp_server"],
      "cwd": "aieng-ui/backend",
      "env": {
        "AIENG_BACKEND_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

If you don't use conda, point `command` at the interpreter that has build123d
directly, e.g. `"command": "/path/to/venv/bin/python", "args": ["-m", "app.mcp_server"]`.

## Per-agent config quick reference

Use the configuration for your client. The checked-in launchers expect the
`aieng311` Conda environment. For a standalone install, use the snippets above.

| Agent | Config it reads | Status in this repo |
|-------|-----------------|---------------------|
| Claude Code | `.mcp.json` (project root) | ✅ committed |
| VS Code / GitHub Copilot | `.vscode/mcp.json` | ✅ committed |
| OpenAI Codex | `.codex/config.toml` (trusted project) or `~/.codex/config.toml` (user) | Project configuration included |
| Cursor | `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global) | ✅ committed (`.cursor/mcp.json`) |
| Cline (VS Code ext.) | its own `cline_mcp_settings.json` (VS Code globalStorage) | copy the server block below into Cline's MCP settings |

Every agent also reads the workspace-root `AGENTS.md` (Codex/Cursor natively;
Claude Code via `CLAUDE.md` `@import`; Copilot via `.github/copilot-instructions.md`).

For per-client transport / prompt-resource visibility / approval-behavior
support — including which paths are tested vs documented — see the
[MCP client compatibility matrix](docs/mcp_client_compatibility.md).

### Codex (source checkout)

[Codex supports project MCP settings](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)
in trusted projects. The repository includes `.codex/config.toml`. Use it when
the backend package is importable from the checkout in `aieng311`.

For a user-level setup instead, add the following block to `~/.codex/config.toml`
and replace the placeholder with your clone's absolute path. Avoid registering
the same server twice.

```toml
[mcp_servers.aieng-workbench]
command = "conda"
args = ["run", "-n", "aieng311", "--no-capture-output", "python", "-m", "app.mcp_server"]
cwd = "<absolute-path-to-clone>/aieng-ui/backend"

[mcp_servers.aieng-workbench.env]
AIENG_BACKEND_URL = "http://127.0.0.1:8000"
```

Codex reads the project-root `AGENTS.md` automatically when the workspace is
trusted, so it gets the full guide on its own.

### Verifying the connection

After editing the config, restart Claude Code. Then ask:

> List the tools available from the aieng-workbench MCP server.

Claude Code should enumerate the registered tools. A second smoke test:

> Use aieng-workbench to inspect the project with id `<your-project-id>`.

This should fire `aieng.inspect_package` and return the semantic summary.

### Local agent health/preflight diagnostics

The FastAPI backend exposes local-agent readiness separately from MCP tool
listing:

```powershell
curl http://127.0.0.1:8000/api/local-agents/capabilities
curl http://127.0.0.1:8000/api/local-agents/preflight
curl "http://127.0.0.1:8000/api/local-agents/preflight?adapter=claude-code"
```

`/api/local-agents/capabilities` is the backward-compatible embedded-chat selector
summary. New UI flows should use an external MCP agent connected to this server;
these local-agent/autopilot endpoints are retained for compatibility and
maintainer diagnostics. `/api/local-agents/preflight` is the maintainer/debug
contract. Each adapter
entry includes `available`, normalized `status` (`ready`, `missing_binary`,
`auth_error`, `timeout`, `session_not_found`, `unsupported_flag`,
`unknown_error`), feature flags, an `actionable_fix`, and safe diagnostics
(resolved executable path, cwd, platform, PATH summary, and environment variable
names). Diagnostics may list `ANTHROPIC_*`, `CLAUDE_*`, `OPENAI_*`, or
`CODEX_*` variable **names**, but must not expose token/key values.

Claude Code-specific notes:

- The adapter does **not** pass `--bare` by default. `--bare` can make an
  otherwise-authenticated Windows Claude Code CLI report `Not logged in`; only
  opt in with `AIENG_CLAUDE_CODE_BARE=1` for explicit diagnostics.
- Plain CLI preflight mirrors the manual command
  `claude -p "Say hello" --output-format json`. Its timeout defaults to 20s and
  can be overridden with `AIENG_CLAUDE_PREFLIGHT_TIMEOUT_SECONDS`.
- Runs created without a chat `session_id` derive a stable run-based Claude
  session id, so step 0 and approval/continue/resume steps address the same CLI
  conversation.
- `session_not_found` means the CLI could not resume the requested conversation;
  inspect adapter diagnostics or start a fresh run.

### Autopilot stale-run recovery semantics

`GET /api/agent/autopilot/runs/{run_id}` returns the persisted run plus:

- `stale`
- `recovery_state`: `active`, `needs_resume`, `waiting`, or `terminal`
- `stale_reason` when applicable

A persisted `status="running"` run becomes `stale=true` /
`recovery_state="needs_resume"` only when the backend has no live worker for it
and `updated_at` is older than the conservative stale threshold. The backend
does not rewrite it to `failed`. `awaiting_approval`, `blocked`, and `chatting`
are waiting states; `completed`, `failed`, and `cancelled` are terminal.

Stale running runs can be cleaned up safely with:

```powershell
curl -X POST http://127.0.0.1:8000/api/agent/autopilot/runs/<run_id>/cancel
```

The cancel path persists `status="cancelled"`, emits one public
`run_cancelled` terminal event, and repeated cancel calls on terminal runs are
no-ops.

### Autopilot event contract metadata

Agent transcript events remain backward compatible: consumers may continue to
use `type`, `status`, `content`, and `payload`. The backend also annotates live
and persisted events with:

- `category`: `status`, `progress`, `terminal`, `tool`, `approval`,
  `user_input`, `artifact`, or `diagnostic`
- `visibility`: `public` or `diagnostic`
- `user_visible`: boolean

The same fields are mirrored into `payload` because the current SQLite event
table stores payload JSON rather than dedicated metadata columns. Frontends
should use these fields to keep user-facing timelines compact:

- show `user_visible=true` rows by default;
- keep `visibility="diagnostic"` rows available in details/debug views;
- treat `agent_phase_changed` as diagnostic progress when it duplicates a
  public progress/status row for the same phase;
- treat `awaiting_approval`, `blocked`, and `chatting` as waiting states, not
  terminal failures;
- treat public terminal rows (`category="terminal"`) as mutually exclusive run
  endings. A normal completion emits one public `run_status_changed/completed`;
  a stale or user cancel emits one public `run_cancelled/cancelled`.

`tool_failed` is classified as a public `tool` event so the UI can show the
tool-level error without confusing adapter/tool failures with user cancellation.

## CAD modelling without an API key (agent writes the code)

Building a model needs no API key: the agent (Claude Code, Codex, …) writes the
build123d code itself and the framework just executes it. Only `cad.refine`
calls Claude from the backend, with `ANTHROPIC_API_KEY`, to rewrite an existing
model from feedback.

The enabling tool is **`cad.execute_build123d`** (requires an approved modeling plan):

- Input: `{ project_id, code, mode?, write_files?, timeout?, thumbnail? }`
- `code` is a full build123d script that binds the model to a variable named
  `result` and **omits export calls** (the runner adds `export_step` /
  `export_stl` / `export_gltf`).
- **Name parts**: set `.label` on shapes and combine with `Compound` — labels become
  named parts in `topology_map.json` / `feature_graph.json` you can reference later.
- **Color parts**: set `.color = Color(r, g, b)` (RGB in 0..1) — colors render in
  the agent thumbnail and travel through to the GLB the UI viewer displays.
- **`mode`**: `replace` (default) or `append`. In append the previous model is exposed
  as `previous_result`; your code adds to it and still reassigns `result`.
- The tool runs the code in a sandboxed subprocess, writes `geometry/source.py`,
  `generated.step`, `preview.stl/.glb`, `topology_map.json`, `feature_graph.json`,
  and sets the project to `viewer_ready_glb`.
- **Returns**: a **2×2 multi-view PNG contact sheet** (front / side / top / iso) so
  the agent can verify silhouette and alignment from four angles at once, plus
  `named_parts`, `parts_added`, `mode`, `used_base`, topology summary, a
  preview URL, and a deterministic **`geometry_report`** (see below). When a
  reference image is attached, the layout expands to 2×3 with the reference
  filling the right column.

Companion read-only tool **`cad.get_source`** returns the accumulated source and
`{named_parts, has_base}` — call it before an incremental edit to decide replace vs
append and see which named parts already exist.

## Shape IR conversion path

`aieng.convert` accepts `.shape.json` / `.shape_ir.json` files in addition to
STEP/STP and FCStd. The core `shape_ir_reference` converter records the source
IR, projects semantic topology/features, and writes generated build123d
`geometry/source.py` without executing a CAD kernel. In the workbench runtime,
`aieng.convert` then executes that generated source by default and writes:

- `geometry/generated.step`
- `geometry/preview.stl`
- `geometry/preview.glb` when GLB export succeeds
- refreshed `geometry/topology_map.json`
- refreshed `graph/feature_graph.json`

Set `executeShapeIr: false` to keep the conversion evidence-only. Shape IR node
`type` / `kind` / `operation` values compile to the existing helper targets:
`lofted_stack`, `rounded_box`, `capsule`, `swept_tube`, `revolved_profile`,
`organic_blend`, plus primitive fallbacks (`box`, `cylinder`, `sphere`,
`tapered_cylinder`/`cone`). Example:

```json
{
  "parts": [
    {"id": "torso", "type": "lofted_stack", "sections": [[0,120,80],[200,150,90],[392,60]]},
    {"id": "head", "type": "sphere", "radius": 45, "location": [0,0,440]},
    {"id": "body", "type": "organic_blend", "children": ["torso", "head"], "radius": 12}
  ]
}
```

### Quantitative geometry report (numeric self-review)

Every `cad.execute_build123d` and `cad.edit_parameter` response carries a
`geometry_report` so the agent judges form from numbers, not just the low-res
thumbnail (LLMs read ratios far more reliably than 3D renders):

- `overall_proportions` — normalized H:W:D of the whole model (largest dim = 1.0).
- `parts[].ratio_to_largest` — each named part's size vs the biggest part.
- `symmetry[]` — for left/right name pairs (`arm_L`/`arm_R`, `motor_pod_FL`/`FR`):
  `ok:false` flags an asymmetric pair, `align_residual_mm` is how far off the
  mirror is, `status:missing_partner` means only one side was named.
- `gaps[]` / `floating_parts` — `status:floating` flags a detached part (usually a
  coordinate typo); `touching` means parts connect as intended.

### Measured STEP change list

After exporting, run this in the installed workbench environment:

```sh
python -m app.step_change_list ORIGINAL.step EDITED.step
```

This creates `EDITED.changes.md` beside the edited STEP and refuses to overwrite
it. Use exports in the same coordinate system. The list covers matched
axis-aligned diameters and counterbore depths in mm. An empty list does
not establish that the models are identical.

### Fast parametric edits — `cad.edit_parameter` (approved modeling plan)

For pure dimensional tweaks of an existing model, prefer `cad.edit_parameter`
over regenerating: it replaces a named **UPPER_SNAKE_CASE** constant in
`geometry/source.py` and re-executes build123d — no LLM, sub-second to a few
seconds, fully reproducible.

- Input: `{ project_id, featureId, parameterName, newValue, timeout? }`
- `featureId` / `parameterName` come from the feature's `parameters` block in
  `feature_graph.json` (each carries a `cad_parameter_name` → the source constant).
- The value is validated against the parameter's declared `min_value`/`max_value`.
  If the edit breaks the build, the package is left untouched and an error is
  returned — the prior geometry is preserved.
- Works only when the source declares dimensions as named constants. Generated
  code does this automatically (system-prompt rule); hand-written code should too:
  `MOTOR_POD_RADIUS = 3` rather than a bare `3` inline.
- **`regression_diff`** in the response compares before/after topology by named
  part so a bad edit can't silently warp unrelated geometry. `verdict` is one of
  `clean` (only the target moved), `collateral_change` (WARNING — `collateral_parts`
  also moved; the constant is likely shared), `identical` (no-op / wrong constant),
  or `topology_changed` (a part appeared/disappeared). Collateral is not judged for
  `Global Parameters` edits, since shared dims are meant to move many parts.

### Part-level edits — `cad.replace_part` / `cad.remove_part` (approved modeling plan)

`append` only adds geometry. To fix or drop ONE part of a model without
resubmitting the whole script:
- `cad.remove_part { project_id, label }` — drops the part with that build123d
  `.label`.
- `cad.replace_part { project_id, label, code }` — swaps it for new build123d
  `code` (must reassign `result` to the new part and set `result.label`). The
  high-level helpers (lofted_stack, capsule, …) are available in `code`.

Both append a transform step to `geometry/source.py` (keeping the stored script
self-consistent), re-execute build123d (no LLM), and return a `regression_diff`.
**This is what makes step-by-step modelling visible**: build the model
incrementally with `append` + part-level edits and the viewer updates after each
call, so the user watches it assemble rather than seeing one monolithic build.

### Organic vs mechanical models — `model_kind`

`cad.execute_build123d` accepts `model_kind` (default `auto`). The feature-graph
heuristics (bolt-pattern detection, base-plate detection) are meant for
mechanical parts; on a character/vehicle/product they mislabel limb cylinders as
`mounting_hole_pattern` and the bottom face as a `base_plate`. Pass
`model_kind="organic"` to skip them (or `"mechanical"` to force them). `auto`
infers from part labels + whether the organic helpers are used. The resolved kind
is echoed in `feature_graph.model_kind`.

### Reference image calibration (recommended for named real-world targets)

When modelling a real product / character / vehicle, attach a reference image once
with **`cad.set_reference_image`** (pass `image_url` for an HTTP fetch or
`image_path` for a local file) BEFORE the first `cad.execute_build123d`. The image
is decoded, downscaled to fit 800×800, and stored as `geometry/reference.png` in
the project's `.aieng` package. Every subsequent `cad.execute_build123d` thumbnail
then tiles the reference next to the four views so the agent can compare
proportions against the truth instead of relying on memory.

### Autopilot CAD quality gate

The Local Agent Autopilot prompt is intentionally token-light: it asks the agent
to form a compact CAD brief before requesting `cad.execute_build123d`, then put
only a short approval summary in `user_message`. After an approved CAD mutation,
the backend runs read-only `cad.critique` automatically when registered and
compacts findings to the top blockers before feeding them back to the agent. This
keeps modeling iterations grounded without carrying full topology/audit payloads
through every prompt.

### Engineering audit (manufacturability check)

For mechanical parts (brackets, housings, fixtures, manifolds), label parts with
the canonical types from `aieng/src/aieng/schemas/feature_graph.schema.json` —
`base_plate` / `mounting_hole` / `mounting_hole_pattern` / `rib` / `boss` /
`flange` / `interface_face` / `wall` / `cover`. Then call **`cad.critique`** to
get a deterministic engineering audit: minimum wall thickness (3mm CNC default),
standard hole sizes, and floating-component detection. Returns a verdict
(`skipped` / `passes` / `passes_with_notes` / `passes_with_warnings` / `fails_audit`) plus
structured findings (severity, rule, affected feature, observation, suggested
fix) and a `fail_first_objections` list of the top blocking issues. In auto mode, check `summary.engineering_audit_run`. A skipped audit is not a pass. Re-extract old STEP topology and features to distinguish exterior cylinders from bores. For optional cutter screening during sizing, see the [optimization guide](../../docs/prompt-guide.md#5-optimize-the-size).

### Example session in Claude Code (incremental, named parts)

> Using aieng-workbench, build a quadcopter for project `6bdf0813f7c6`: start with the
> central body, then add the four motor pods.

Step 1 — `cad.get_source` shows `has_base: false`, so build the base with `mode: "replace"`:

```python
from build123d import *
body = Box(80, 80, 15); body.label = "fuselage"
result = Compound(children=[body])
```

Step 2 — `mode: "append"` adds onto `previous_result`, naming each new part:

```python
from build123d import *
pods = []
for i, (x, y) in enumerate([(40, 40), (-40, 40), (40, -40), (-40, -40)]):
    p = Cylinder(6, 20); p.label = f"motor_pod_{i+1}"
    pods.append(p.translate((x, y, 0)))
result = Compound(children=[previous_result, *pods])
```

Approve each call when prompted. The response's `parts_added` confirms exactly what each
step introduced, and the thumbnail lets you verify the shape before continuing. The model
is written to the package and the React workbench viewer updates automatically.

> **Note on the live build animation:** the in-UI step-by-step build animation
> (`CadProgressPanel`) only fires for generations that go through the backend
> SSE endpoint. When Claude Code drives generation via this MCP tool, you see
> the result after execution, not a live in-UI build. Bridging MCP-driven
> execution events back to the live UI is a planned follow-up (Phase 2 + B2).

## Approval-gated tools

Ordinary CAD build/edit tools use a plan-first confirmation contract: the agent
should prefer its native interactive question tool: Claude Code
`AskUserQuestion`, Codex `request_user_input`, or the client equivalent, with
Approve / Revise / Cancel options. This suspends and resumes the same task rather
than ending the conversation. If that capability is unavailable, the agent calls
the approval-gated, no-write `cad.confirm_modeling_plan` fallback so the MCP
client displays its permission dialog. After approval it may run
`cad.execute_build123d`, `cad.edit_parameter`, `cad.replace_part`,
`cad.remove_part`, and `cad.refine` repeatedly within that approved plan. These
execution tools advertise `readOnlyHint=false` but do not request per-call
approval.

High-risk operations such as `cad.restore_snapshot`, `cae.run_solver`,
`aieng.delete_project`, and `aieng.apply_shape_ir_patch` remain
`requires_approval=true`; the MCP server prepends `[APPROVAL REQUIRED]` so the
client can surface the side effect before invocation.

### Approve a bounded analysis task

Use the live viewer with MCP over stdio in managed approval mode.
Start with an agreed engineering brief: project, loads,
constraints and stopping criteria. For an eligible managed MCP request, check
the project and listed tools on the card. Choose **Allow up to 3 tool calls**
to cover this request and two more. Use **Adjust tools and call limit** to
narrow the list or set a total of 1–8 calls. You can still approve the
current request alone or deny it.

The viewer can cover project-local CalculiX runs (`cae.run_solver`), simulation
pipelines (`cae.run_simulation_pipeline`) and mesh studies
(`cae.mesh_convergence`). The broker checks each request against the selected
tools, project, MCP session and supported inputs. A failed operation still
uses a call. One mesh study can launch several solves. This budget counts
tool calls, not solver launches, elapsed compute time or money.

Use a fresh run ID. For `cae.run_solver`, explicitly set `overwrite: false`
and use `simulation/runs/<run_id>/solver_input.inp` in the project. Omitting
the flag would allow the solver to replace results, so the viewer asks for
individual approval instead. The pipeline also excludes overwrites and
external AI options from reusable approval.

The grant expires after 30 minutes or when the calls run out. The viewer shows
the remaining count and **Revoke** stops future use. It does not cancel a
running solve. A different session cannot reuse the grant. Requests outside
scope follow normal approval rules. Keep the viewer connected. This option
does not change headless modes, client prompts or the CAD plan agreement above.

### Operating modes

There are three MCP-first operating modes:

1. **Workbench-managed approval mode** (recommended local viewer mode): set
   `AIENG_MCP_MANAGED_APPROVAL=1` and `AIENG_BACKEND_URL` in the MCP server
   environment. The MCP server routes every approval-gated tool through the
   backend approval broker before execution, so the viewer's approval card is
   authoritative even if the connecting client has allow-listed the tool. If the
   broker/viewer is unavailable, the gated call is denied fail-safe.
2. **Client-managed approval mode**: leave both approval env flags unset.
   Approval-gated tools are advertised as `[APPROVAL REQUIRED]` and with the
   standard MCP `readOnlyHint=false` / `destructiveHint=true` annotations. The
   connecting MCP client is responsible for prompting the human before
   invocation. Use this only with a client permission UX you trust. Do not
   allow-list gated tools in Claude Code, and run Codex with
   `approval_policy="on-request"` (or `--ask-for-approval on-request`).
   An agent sentence such as "please confirm" is not approval. The agent should
   invoke `cad.confirm_modeling_plan`, let the client display the confirmation,
   and continue in the same task after approval.
3. **Hard-block planning/inspection mode**: set
   `AIENG_MCP_BLOCK_APPROVAL_TOOLS=1` in the MCP server environment. In this
   mode the MCP server rejects every registry tool with `requires_approval=true`
   before forwarding to the backend or invoking the runtime in-process. The
   structured response uses `status="error"` and `code="approval_blocked"`.

Hard-block mode is useful for safe inspection, planning, and prompt/resource
discovery and takes precedence over managed approval. It cannot execute CAD
mutations, package mutations, or solver runs. Disable the flag and use
workbench-managed approval when the human wants to perform those side effects
with the live viewer in the loop.

For the full constraint migration audit, see
[`../docs/mcp_constraint_migration_checklist.md`](../docs/mcp_constraint_migration_checklist.md).

## How tool calls reach the workbench

```text
Claude Code
   │ (stdio JSON-RPC: tools/call)
   ▼
mcp_server.py:_make_handler(name)
   │
   ▼
runtime.invoke_tool(name, args)
   │
   ▼
the same closure registered in app_factory.create_app()
   │
   ▼
package on disk / runtime state / etc.
```

This means the FastAPI HTTP backend does **not** need to be running for Claude
Code to use the workbench — the MCP server boots its own in-process copy of
the runtime registry. Run both concurrently if you also want the React UI to
stay live.

## Adding a JSON schema to a new tool

1. Add an entry to `app/runtime_tool_schemas.py:TOOL_SCHEMAS`.
2. At the registration call in `app_factory.py`, pass
   `input_schema=_schema("<tool.name>")`.
3. Run `pytest tests/test_mcp_server.py::test_high_frequency_tools_carry_curated_schema`
   to confirm it's surfaced.

The curated-schema approach is intentional: auto-deriving schemas from handler
signatures gives low-quality output because tool handlers all have the same
`(inp: dict, ctx: dict)` signature.

### Provider-compatible schema design

Some MCP providers (e.g. OpenAI Codex, Kimi Code CLI) require tool input schemas
to be a plain object at the top level and reject ``oneOf`` / ``anyOf`` / ``allOf`` /
``enum`` / ``not`` at the schema root.  Keep every schema in ``TOOL_SCHEMAS`` as:

```json
{
  "type": "object",
  "properties": { ... },
  "required": [ ... ]
}
```

If a parameter has multiple valid shapes (e.g. a legacy alias), prefer explicit
optional fields and runtime validation over a top-level union.  The regression
guard is ``pytest tests/test_mcp_server.py::test_all_mcp_tool_schemas_are_provider_compatible``.
A standalone validator also lives at ``scripts/validate_mcp_schemas.py``.
