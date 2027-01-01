"""Agent setup "doctor" — one-shot wiring diagnostics (#229).

A first-time user juggling agent + MCP + conda + backend needs a single
"is everything wired?" check. This module answers it portably for ANY CLI agent
(Claude Code, Codex, Cursor, Kimi, …) — not just the VSCode panel — by checking:

1. **MCP config** — does a known client config reference the ``aieng-workbench`` server?
2. **Backend** — if a backend URL is configured, is ``/api/health`` reachable and ok?
3. **Tools** — does the MCP server expose a non-empty tool set?
4. **Analysis stack** — can this Python import gmsh (build123d for CAD-only) and the
   thumbnail renderer (matplotlib, Pillow)?
5. **Solver** — does the CalculiX command resolve (unless CAD-only)?
6. **Workbench** — is the built browser interface in this install?

Each check carries a status (``ok`` / ``warn`` / ``fail`` / ``skipped``) and an
actionable fix hint. The logic is pure: the filesystem root, backend URL, tool
count, and HTTP getter are all injected, so it is fully unit-testable without a
live backend or client.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

SERVER_KEY = "aieng-workbench"

# Known per-client MCP config locations, relative to a search root.
MCP_CONFIG_CANDIDATES: tuple[str, ...] = (
    ".mcp.json",          # Claude Code
    ".vscode/mcp.json",   # VS Code / GitHub Copilot
    ".cursor/mcp.json",   # Cursor
    ".codex/config.toml", # Codex (see MCP_SETUP.md)
)

# ASCII-only markers: a first-time user's console may be cp1252 (Windows), where
# unicode glyphs raise UnicodeEncodeError on print — defeating the diagnostic.
_STATUS_ICON = {"ok": "OK", "warn": "WARN", "fail": "FAIL", "skipped": "SKIP"}


def _check_mcp_config(root: Path) -> dict[str, Any]:
    found: list[str] = []
    non_utf8: list[str] = []
    for rel in MCP_CONFIG_CANDIDATES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            if SERVER_KEY in path.read_text(encoding="utf-8"):
                found.append(rel)
        except UnicodeDecodeError:
            non_utf8.append(rel)
        except OSError:
            continue
    if found:
        return {
            "name": "mcp_config",
            "status": "ok",
            "detail": f"'{SERVER_KEY}' referenced in {', '.join(found)}",
            "fix": None,
        }
    if non_utf8:
        return {
            "name": "mcp_config",
            "status": "warn",
            "detail": f"Could not read as UTF-8: {', '.join(non_utf8)}",
            "fix": "If this is your client config, save it as UTF-8 and rerun --doctor.",
        }
    return {
        "name": "mcp_config",
        "status": "warn",
        "detail": f"No MCP config referencing '{SERVER_KEY}' found under {root}",
        "fix": (
            "Add the aieng-workbench MCP server to your client config (see "
            "aieng-ui/backend/MCP_SETUP.md). For Claude Code this is .mcp.json in the repo root."
        ),
    }


def _check_backend(backend_url: str | None, http_get: Callable[[str], Any]) -> dict[str, Any]:
    if not backend_url:
        return {
            "name": "backend",
            "status": "skipped",
            "detail": "No backend URL configured — the MCP server runs self-contained and serves the workbench itself when asked.",
            "fix": None,
        }
    try:
        data = http_get(f"{backend_url}/api/health")
    except Exception as exc:  # noqa: BLE001 - any transport error is a clear fail
        return {
            "name": "backend",
            "status": "fail",
            "detail": f"Backend at {backend_url} is unreachable: {type(exc).__name__}: {exc}",
            "fix": (
                "Start it: conda activate aieng311; cd aieng-ui/backend; "
                "uvicorn app.main:app --reload --port 8000 -- or omit the backend URL to run headless."
            ),
        }
    if isinstance(data, dict) and data.get("status") == "ok":
        return {
            "name": "backend",
            "status": "ok",
            "detail": (
                f"Backend healthy at {backend_url} "
                f"({data.get('runtime_tool_count', '?')} runtime tools)"
            ),
            "fix": None,
            "data": {
                "runtime_tool_count": data.get("runtime_tool_count"),
                "cad_tool_count": data.get("cad_tool_count"),
            },
        }
    return {
        "name": "backend",
        "status": "warn",
        "detail": f"Backend at {backend_url} responded without status=ok",
        "fix": "Check the backend logs; the process may be starting or unhealthy.",
    }


def _check_tools(tool_count: int | None) -> dict[str, Any]:
    if tool_count and tool_count > 0:
        return {
            "name": "tools",
            "status": "ok",
            "detail": f"MCP server exposes {tool_count} tools",
            "fix": None,
        }
    return {
        "name": "tools",
        "status": "fail",
        "detail": "MCP server registered 0 tools",
        "fix": (
            "The runtime tool registry failed to populate — reinstall the backend "
            "(pip install -e aieng-ui/backend) and check for import errors."
        ),
    }


#: Modules an install needs beyond its declared core, and what is lost without each.
_THUMBNAIL_MODULES = {
    "matplotlib": "the four-view thumbnail returned with each build",
    "PIL": "the four-view thumbnail and reference images",
}
ANALYSIS_MODULES = {"gmsh": "meshing, so no CAE analysis can run", **_THUMBNAIL_MODULES}
CAD_MODULES = {"build123d": "CAD model generation", **_THUMBNAIL_MODULES}

_INSTALL_HINT = (
    "Install the server with the [cad] or [full] extra (see INSTALL.md); "
    "in a checkout, pip install -e 'aieng-ui/backend[cad]'."
)


def _check_analysis_stack(
    missing_modules: dict[str, str] | list[str] | None, *, cad_surface: bool
) -> dict[str, Any]:
    if missing_modules is None:
        return {"name": "analysis_stack", "status": "skipped", "detail": "not checked", "fix": None}
    if not missing_modules:
        engine = "build123d" if cad_surface else "mesher"
        return {"name": "analysis_stack", "status": "ok",
                "detail": f"{engine} and thumbnail renderer import", "fix": None}
    modules = CAD_MODULES if cad_surface else ANALYSIS_MODULES
    required = "build123d" if cad_surface else "gmsh"
    if not isinstance(missing_modules, dict):
        missing_modules = {m: "not installed" for m in missing_modules}
    lost = "; ".join(
        f"{m} ({why}): {modules.get(m, 'unknown')}" for m, why in missing_modules.items()
    )
    fix = _INSTALL_HINT
    if "libGLU.so.1: cannot open shared object file" in missing_modules.get("gmsh", ""):
        fix = (
            "Ask the system administrator to provide the GLU runtime "
            "(libglu1-mesa on Ubuntu or Debian), then rerun --doctor."
        )
    return {
        "name": "analysis_stack",
        "status": "fail" if required in missing_modules else "warn",
        "detail": f"cannot import {', '.join(missing_modules)} ({lost})",
        "fix": fix,
    }


def _check_solver(ccx: tuple[list[str] | None, str] | None, *, cad_surface: bool) -> dict[str, Any]:
    if cad_surface:
        return {"name": "solver", "status": "skipped",
                "detail": "simulation unavailable in CAD-only mode", "fix": None}
    if ccx is None:
        return {"name": "solver", "status": "skipped", "detail": "not checked", "fix": None}
    command, reason = ccx
    if command:
        return {"name": "solver", "status": "ok",
                "detail": f"CalculiX resolves to: {' '.join(command)}", "fix": None}
    return {
        "name": "solver",
        "status": "fail",
        "detail": f"CalculiX (ccx) not found: {reason}",
        "fix": (
            "Install CalculiX and set AIENG_CCX_CMD in the server's environment, "
            "e.g. '<absolute path to conda> run -n calculix-env ccx' (INSTALL.md step 3)."
        ),
    }


def _check_workbench(installed: bool | None) -> dict[str, Any]:
    if installed is None:
        return {"name": "workbench", "status": "skipped", "detail": "not checked", "fix": None}
    if installed:
        return {"name": "workbench", "status": "ok",
                "detail": "browser workbench installed; ask the agent to open it", "fix": None}
    return {
        "name": "workbench",
        "status": "warn",
        "detail": "the browser workbench is not in this install; all other tools work",
        "fix": (
            "Reinstall with access to registry.npmjs.org (add --refresh after uvx); in a checkout, "
            "run `npm ci` and `npm run build` in aieng-ui/frontend."
        ),
    }


def run_doctor(
    *,
    root: str | Path,
    backend_url: str | None,
    tool_count: int | None,
    http_get: Callable[[str], Any],
    missing_modules: dict[str, str] | list[str] | None = None,
    ccx: tuple[list[str] | None, str] | None = None,
    workbench: bool | None = None,
    cad_surface: bool = False,
) -> dict[str, Any]:
    """Run all wiring checks and return a structured report. Pure.

    ``missing_modules`` (module -> failure reason, or bare names), ``ccx`` and
    ``workbench`` are the caller's measurements; ``None`` skips that check.
    """
    checks = [
        _check_mcp_config(Path(root)),
        _check_backend(backend_url, http_get),
        _check_tools(tool_count),
        _check_analysis_stack(missing_modules, cad_surface=cad_surface),
        _check_solver(ccx, cad_surface=cad_surface),
        _check_workbench(workbench),
    ]
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        overall = "fail"
    elif "warn" in statuses:
        overall = "warn"
    else:
        overall = "ok"
    return {"overall": overall, "server_key": SERVER_KEY, "checks": checks}


def format_report(report: dict[str, Any]) -> str:
    """Render a doctor report as human-readable text with fix hints."""
    overall = str(report.get("overall", "?")).upper()
    lines = [f"aieng-workbench doctor: {overall}", ""]
    for check in report.get("checks", []):
        icon = _STATUS_ICON.get(check.get("status"), "?")
        lines.append(f"  [{icon}] {check.get('name')}: {check.get('detail')}")
        if check.get("fix"):
            lines.append(f"      -> fix: {check['fix']}")
    return "\n".join(lines)
