# Install CAD/CAE Copilot (instructions for an AI agent)

This page is written for the agent doing the install. A person only needs to
paste one line into their agent:

```text
Install the CAD/CAE Copilot MCP server by following
https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md
```

For STEP review, start with [First STEP job](#first-step-job). No permanent registration is required when the agent can start a temporary MCP session.

For a full simulation install, the doctor in step 4 must report the analysis stack and
the solver as OK. Register the server with the user's agent client. No
API key is needed: the workbench runs on the user's machine and the agent brings
its own model.

Ask the user before anything that needs administrator rights (`sudo`, a system
package manager). None of the steps below edit a shell profile.

## First STEP job

For a STEP-only request, use this route instead of the full simulation setup.
If the client already lists `aieng_compare_files`, `cad_validate_targets` and
`report_generate`, start the job directly. Otherwise check uv as in steps 1–2.
Ask before installing software. No solver or model API key is needed for this job.

Run the CAD check once:

```bash
uvx --python 3.12 --from "aieng-workbench-mcp[cad] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --cad-tool-surface --doctor
```

Require tools and the CAD stack to pass. A skipped solver and a missing client
registration are expected here. For a temporary stdio session, repeat the same
command with `--data-dir <new-absolute-directory>` in place of `--doctor`.
Use the client's built-in MCP support or the Python MCP SDK (`ClientSession` and
`stdio_client`) if available. Keep the default approval checks. If your client
requires registration, use
step 5 with the CAD command above, keep `--cad-tool-surface`, omit `--doctor`
and restart once. Resume the original request instead of the beam exercise.
Do not register a permanent server just for a temporary trial.

For two STEP revisions:

1. Call `aieng_compare_files` with absolute `old_path`, `new_path` and a fresh
   HTML `output_path`. This checks geometry, not fit.
2. For interference checks, import the revisions in separate scratch projects.
   Identify the affected bodies from each model. Compare their nominal overlaps
   with the other bodies using `cad_validate_targets`. Keep unresolved pairs
   visible. An unchanged bounding box does not establish clearance.
3. Save the fit evidence with `report_generate` in HTML. Use the same ordered
   targets and matching acceptance ID for the reviewed revision. Return the
   report paths, disposition and limits. Never overwrite the inputs.

If no files are supplied and the user wants a sample, use the sample plate in
the [quick start](README.md#quick-start). Stop here for CAD-only requests.

## 1. Check what is already there

```bash
uv --version        # runs the MCP server
```

On Windows, use **uv 0.12.13 or later**. Earlier versions can fail with
`Failed to update Windows PE resources` while creating command launchers.
[uv 0.12.13 changed how it writes Windows launchers](https://github.com/astral-sh/uv/pull/18713).

## 2. Install or update uv if needed

If uv is missing, follow the [official installation guide](https://docs.astral.sh/uv/getting-started/installation/).
If Windows has an older version, update it using the original installation method.
Open a new shell and run `uv --version` and `uvx --version` to confirm both meet
the Windows minimum before continuing.

## 3. Install the CalculiX solver (`ccx`)

Nothing to install: the commands below add the [`cad-ccx`](https://pypi.org/project/cad-ccx/)
package, a prebuilt CalculiX 2.23 for Windows x64, macOS and Linux (x86_64 and
arm64). CalculiX is GPL-2.0 and runs as a separate program. A `ccx` already on
`PATH` is used first.

**Only if uvx finds no `cad-ccx` build for this platform:** remove
`--with cad-ccx==2.23.0` from the commands and install CalculiX with
`sudo apt install calculix-ccx` (Debian/Ubuntu, after asking the user) or into its
own conda environment, which the server finds by itself:

```bash
conda create -y -n calculix-env -c conda-forge calculix
```

To choose a particular `ccx`, set the server's `AIENG_CCX_CMD`; see
[MCP_SETUP.md](https://github.com/armpro24-blip/cad-cae-copilot/blob/main/aieng-ui/backend/MCP_SETUP.md).

## 4. Fetch and check the MCP server

Use Python 3.12 for both the doctor and the registered server. This avoids
CAD dependency resolution failures on Python 3.14.
The full server command, used again in step 5:

```text
uvx --python 3.12 --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" --with cad-ccx==2.23.0 aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

This tracks `main`. To pin a release, add `@<tag>` after both `.git`, for
example `.git@v0.1.0-alpha.6`. That release has no browser workbench, and
alpha.5 or earlier also lack the mesher and thumbnail dependencies. `uvx` keeps the environment it built, so to
update later run any of these commands once with `--refresh` after `uvx`. The
server expands `~` in `--data-dir` itself; any absolute path works too.

Run the doctor once. On a cold cache the first run
downloads the CAD kernel and mesher (up to a few hundred MB) and builds the
browser workbench, which brings its own Node.js. Doing it here keeps the client's
first start from timing out:

```bash
uvx --python 3.12 --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" --with cad-ccx==2.23.0 aieng-workbench-mcp --doctor
```

Required result:
`[OK] tools`, `[OK] analysis_stack` and `[OK] solver`. `[WARN] mcp_config`
is expected: it only looks for config files in the current directory, and a
user-scope registration lives elsewhere. `[SKIP] backend` is normal. Fix any `FAIL` from its
`-> fix:` line before going on. `[WARN] workbench` means only the browser view is
missing; its `-> fix:` line says how to add it.

## 5. Register the server with the agent client

**Claude Code** (user scope works in every project):

```bash
claude mcp add aieng-workbench --scope user -- uvx --python 3.12 --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" --with cad-ccx==2.23.0 aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

With `--scope project` instead, the server is written to `.mcp.json` and stays
"pending approval" until the user approves it in an interactive session.

**Codex:**

```bash
codex mcp add aieng-workbench -- uvx --python 3.12 --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" --with cad-ccx==2.23.0 aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

**Cursor, VS Code, other clients:** add a stdio server named `aieng-workbench`
with command `uvx` and the arguments from step 4. Config file locations:
<https://github.com/armpro24-blip/cad-cae-copilot/blob/main/aieng-ui/backend/MCP_SETUP.md#per-agent-config-quick-reference>.

## 6. Hand over to the user

An agent cannot restart its own client, and MCP servers load when the client
starts. Tell the user:

1. Restart the agent client (or start a new session).
2. Ask, for example:

   ```text
   Model a 200 x 20 x 10 mm aluminium cantilever, fix one end, put 100 N
   downwards on the other and tell me the tip deflection.
   ```

   The agent shows a modeling plan for approval before it builds. The answer
   should come from `cae.run_simulation_pipeline`. For Al6061-T6
   (E = 69 GPa), Euler-Bernoulli beam theory gives about 2.3 mm when the 10 mm
   side is vertical and about 0.58 mm when the 20 mm side is.

3. Say "open the workbench" to see the model in the browser. The agent calls
   `aieng_open_workbench`. The page runs on this computer, follows the agent's
   work, and stops when the agent session ends.

## If something fails

| Symptom | Fix |
|---|---|
| The client shows no `aieng` tools | The client was not restarted, the project-scope server was not approved, or the first start timed out: run the step 4 doctor, then restart. |
| The doctor reports `[FAIL] solver` | The command lacks `--with cad-ccx==2.23.0`, or `AIENG_CCX_CMD` names a command the server cannot find: remove it or use an absolute path. |
| Git reports `Filename too long` on Windows | Set `UV_CACHE_DIR` to a short, writable directory for both the installation shell and the agent client. Retry step 4. |
| gmsh cannot load `libGLU.so.1` on Linux | Ask the administrator to install the GLU runtime (`libglu1-mesa` on Ubuntu or Debian). Rerun step 4. |
| The doctor reports missing Python modules in `analysis_stack` | Check that the step 4 command includes the `[full]` extra. |
| The solver exits immediately with no output on Windows | `AIENG_CCX_CMD` points at a conda environment's `ccx.exe`: remove it, or use `<absolute path to conda> run -n <env> ccx`. |
| The doctor reports `[WARN] workbench` | The build could not reach `registry.npmjs.org`. Allow it, then run the step 4 doctor with `--refresh` after `uvx`. |
| The browser says "Not connected" | The agent session that served the page has ended. Ask the agent to open the workbench again. |

## Working on the code

To change the workbench or the server, run them from a clone:
<https://github.com/armpro24-blip/cad-cae-copilot#develop-from-source>.
