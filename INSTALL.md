# Install CAD/CAE Copilot (instructions for an AI agent)

This page is written for the agent doing the install. A person only needs to
paste one line into their agent:

```text
Install the CAD/CAE Copilot MCP server by following
https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md
```

The install is finished when the doctor in step 4 reports the analysis stack and
the solver as OK and the server is registered with the user's agent client. No
API key is needed: the workbench runs on the user's machine and the agent brings
its own model.

Ask the user before anything that needs administrator rights (`sudo`, a system
package manager). None of the steps below edit a shell profile.

## 1. Check what is already there

```bash
uv --version        # runs the MCP server
conda --version     # installs CalculiX (optional on Debian/Ubuntu)
```

Missing tools are installed in steps 2 and 3.

## 2. Install uv (if missing)

Use the official installer for the user's OS:
<https://docs.astral.sh/uv/getting-started/installation/>. Open a new shell, or
use the full path the installer prints, so `uvx` is found.

## 3. Install the CalculiX solver (`ccx`)

**If a conda environment already contains `ccx`, reuse it**, and use its name
as `<ENV>` below. Check with
`conda env list` and look for `Library\bin\ccx.exe` (Windows) or `bin/ccx`
(macOS/Linux) inside an environment.

Otherwise create a dedicated environment, and use `calculix-env` as `<ENV>`. Do
not install CalculiX into another Python environment: it can downgrade OpenSSL
there.

```bash
conda create -y -n calculix-env -c conda-forge calculix
```

No conda? Install Miniforge (<https://conda-forge.org/download/>) first. On
Debian/Ubuntu, `sudo apt install calculix-ccx` also works, after asking the user.

Now build the solver command, called `<CCX COMMAND>` below:

- **conda:** `<CONDA> run -n <ENV> ccx`, where `<CONDA>` is the
  **absolute** path of the conda executable. Find it from `conda info --base`:
  `<base>/Scripts/conda.exe` on Windows, `<base>/bin/conda` elsewhere (the
  `CONDA_EXE` variable holds it too when set, but Git Bash and IDE shells often
  leave it empty). Forward slashes work on Windows, for example
  `C:/Users/me/miniforge3/Scripts/conda.exe run -n calculix-env ccx`. If the
  path contains a space, quote it inside the command, for example
  `"C:/Users/Jane Doe/miniforge3/Scripts/conda.exe" run -n calculix-env ccx`; the
  commands below wrap the whole value in single quotes so those inner quotes
  survive (an apostrophe in the path is then written `'\''` in bash/zsh and
  `''` in PowerShell). The
  absolute path matters because the agent client may start the server without
  conda on `PATH`. On Windows do not point at `ccx.exe` itself: outside its
  activated environment it crashes without output.
- **apt:** `ccx` is on `PATH`; no command is needed.

Check it by running `<CCX COMMAND> -v`. It prints a CalculiX version. `ccx -v`
exits non-zero, so `conda run` adds a "failed" line after the version; that is
expected.

## 4. Fetch and check the MCP server

The server runs straight from this repository with `uvx`; nothing is cloned.
The full server command, used again in step 5:

```text
uvx --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

This tracks `main`. To pin a release, add `@<tag>` after both `.git`; only
releases after v0.1.0-alpha.5 include the mesher and thumbnail dependencies, so
do not pin alpha.5 or earlier. `uvx` keeps the environment it built, so to
update later run any of these commands once with `--refresh` after `uvx`. The
server expands `~` in `--data-dir` itself; any absolute path works too.

Run the doctor once with the solver command set. On a cold cache the first run
downloads the CAD kernel and mesher (up to a few hundred MB); doing it here keeps
the client's first start from timing out:

```bash
# bash / zsh
AIENG_CCX_CMD='<CCX COMMAND>' uvx --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --doctor
```

```powershell
# PowerShell
$env:AIENG_CCX_CMD = '<CCX COMMAND>'; uvx --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --doctor
```

Leave out `AIENG_CCX_CMD` when `ccx` is on `PATH`. Required result:
`[OK] tools`, `[OK] analysis_stack` and `[OK] solver`. `[WARN] mcp_config`
is expected: it only looks for config files in the current directory, and a
user-scope registration lives elsewhere. `[SKIP] backend` is normal. Fix any `FAIL` from its
`-> fix:` line before going on.

## 5. Register the server with the agent client

**Claude Code** (user scope works in every project; put the server name before
`-e`):

```bash
claude mcp add aieng-workbench --scope user -e AIENG_CCX_CMD='<CCX COMMAND>' -- uvx --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

With `--scope project` instead, the server is written to `.mcp.json` and stays
"pending approval" until the user approves it in an interactive session.

**Codex:**

```bash
codex mcp add aieng-workbench --env AIENG_CCX_CMD='<CCX COMMAND>' -- uvx --from "aieng-workbench-mcp[full] @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng-ui/backend" --with "aieng-format @ git+https://github.com/armpro24-blip/cad-cae-copilot.git#subdirectory=aieng" aieng-workbench-mcp --approval-mode client --data-dir ~/.aieng-workbench
```

**Cursor, VS Code, other clients:** add a stdio server named `aieng-workbench`
with command `uvx`, the arguments from step 4, and the environment variable
`AIENG_CCX_CMD`. Config file locations:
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

## If something fails

| Symptom | Fix |
|---|---|
| The client shows no `aieng` tools | The client was not restarted, the project-scope server was not approved, or the first start timed out: run the step 4 doctor, then restart. |
| The doctor reports `[FAIL] solver` | `AIENG_CCX_CMD` is unset or uses a bare `conda` the server cannot find: use the absolute conda path from step 3. |
| The doctor reports `[FAIL] analysis_stack` | The server was installed without the `[full]` (or `[cad]`) extra: use the command from step 4 exactly. |
| The solver exits immediately with no output on Windows | `AIENG_CCX_CMD` points at `ccx.exe` directly: use the `conda run` form. |
| `uvx` fails to resolve build123d / OCP | Add `--python 3.12` after `uvx` (the CAD kernel ships wheels for Python 3.10-3.12). |

## Optional: the 3D viewer

The MCP server alone is enough to model and analyse; each build comes back in
the chat with a four-view picture. The browser viewer (live 3D model, stress
colours, approval cards) needs a clone of the repository, a conda environment
with Python 3.11 and Node.js:
<https://github.com/armpro24-blip/cad-cae-copilot#run-from-source>.
