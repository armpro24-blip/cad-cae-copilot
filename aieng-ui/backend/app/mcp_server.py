"""MCP server exposing the workbench runtime tool registry.

Lets external agents (Claude Code, Cursor, Cline, etc.) drive the workbench
via their own tool-calling harness — no need to reimplement the LLM loop.

Architecture:
    runtime._REGISTRY (single source of truth, registered by create_app)
        │
        ▼
    list_tools_for_mcp() → MCP tool definitions with JSON schemas
        │
        ▼
    FastMCP server → stdio (default) or HTTP (--http)

Usage:
    # stdio (Claude Code-style):
    aieng-workbench-mcp
    python -m aieng_workbench_mcp

    # HTTP transport for debugging or multi-client:
    aieng-workbench-mcp --http --port 8765

The server boots a FastAPI app instance just to trigger the existing
``create_app()`` tool registration; the FastAPI request handlers themselves
are never used. All tool invocations are dispatched through
``runtime.invoke_tool``.
"""

from __future__ import annotations

import argparse
import inspect
import io
import json
import keyword
import logging
import os
import re
import secrets
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
from .mcp_inputs import check_inputs
from .mcp_sdk_compat import ArgModelBase, Context, FastMCP, FuncMetadata, Image
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import ConfigDict

from . import mcp_approval
from . import mcp_tool_surface

logger = logging.getLogger(__name__)


class _PassthroughArgModel(ArgModelBase):
    """Arg model that accepts any fields and forwards them all as kwargs.

    The SDK's inferred model would drop extra fields and insert defaults for
    absent arguments. The runtime needs exactly the fields the client supplied.
    """

    model_config = ConfigDict(extra="allow", arbitrary_types_allowed=True)

    def model_dump_one_level(self) -> dict[str, Any]:
        return dict(self.__pydantic_extra__ or {})

# When set, tool calls are forwarded to the running FastAPI backend's
# /api/agent/invoke-tool endpoint instead of executing in-process. This is what
# lets the React UI render live agent activity (CAD build animation) — the
# single backend process owns state AND emits SSE events. Configure it in the
# Claude Code mcp.json env block: AIENG_BACKEND_URL=http://127.0.0.1:8000
_BACKEND_URL = (os.environ.get("AIENG_BACKEND_URL") or "").rstrip("/")

_GUIDE_REQUIRED_PREFIXES = {
    "cad.": "cad",
    "cae.": "cae",
    "postprocess.": "cae",
    "opt.": "cae",
}
_PACKAGE_GUIDE_TOOLS = {
    "aieng.apply_shape_ir_patch",
    "aieng.convert",
    "aieng.delete_project",
    "aieng.generate_preview",
    "aieng.refresh_semantics",
    "aieng.update_validation_status",
    "aieng.validate",
    "aieng.write_completeness_report",
    "aieng.write_evidence_scaffold",
}


def _guide_guard_enabled() -> bool:
    """Require task-specific guide reads before category tool calls by default."""
    return os.environ.get("AIENG_MCP_REQUIRE_GUIDES", "1") != "0"


_PROJECT_MUTATION_LOCKS: dict[str, threading.Lock] = {}
_PROJECT_MUTATION_LOCKS_GUARD = threading.Lock()
_TOOL_THREAD_LIMITER: Any = None


def _project_mutation_lock(project_key: str) -> threading.Lock:
    """One lock per project, so two writes to the same package cannot interleave."""
    with _PROJECT_MUTATION_LOCKS_GUARD:
        return _PROJECT_MUTATION_LOCKS.setdefault(project_key, threading.Lock())


def _tool_thread_limiter() -> Any:
    """Bound how many tool bodies run at once.

    Without a bound, a client could start dozens of CAD builds and each would
    spawn its own subprocess. The cap keeps the machine usable while still
    letting a liveness ping through during a long call. Override with
    AIENG_MCP_MAX_CONCURRENT_TOOLS.
    """
    global _TOOL_THREAD_LIMITER
    if _TOOL_THREAD_LIMITER is None:
        try:
            capacity = int(os.environ.get("AIENG_MCP_MAX_CONCURRENT_TOOLS", "8"))
        except ValueError:
            capacity = 8
        _TOOL_THREAD_LIMITER = anyio.CapacityLimiter(max(1, capacity))
    return _TOOL_THREAD_LIMITER


def _required_guide_topic(tool_name: str) -> str | None:
    if tool_name in _PACKAGE_GUIDE_TOOLS:
        return "package"
    for prefix, topic in _GUIDE_REQUIRED_PREFIXES.items():
        if tool_name.startswith(prefix):
            return topic
    return None


# CAD tools whose `response_detail` defaults to "compact" when called over MCP.
# The tools themselves default to "full" for the REST/UI callers; an agent gets
# the concise form unless it asks (Anthropic, "Writing tools for agents":
# concise by default, detailed on request). Measured 2026-11-05: agents left it
# unset on cad.edit_parameter and paid ~6k characters per edit for a feature
# graph that cad.list_editable_parameters serves on demand.
_COMPACT_BY_DEFAULT_TOOLS = frozenset({
    "cad.execute_build123d", "cad.edit_parameter", "cad.replace_part", "cad.remove_part",
    "cad.list_editable_parameters",
})


def _guide_required_result(tool_name: str, topic: str, read_topics: set[str]) -> dict[str, Any]:
    return {
        "status": "error",
        "code": "guide_required",
        "tool": tool_name,
        "required_topic": topic,
        "read_topics": sorted(read_topics),
        "message": (
            f"Read aieng_guide with topic={topic!r} once in this MCP session "
            f"before calling {tool_name.replace('.', '_')}. The tool was not executed."
        ),
        "next_call": {"tool": "aieng.guide", "input": {"topic": topic}},
    }


def _open_workbench(app: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Serve the workbench if no backend does, and show it in the user's browser."""
    global _BACKEND_URL
    from . import workbench_server
    from .config import Settings

    if not (_BACKEND_URL and _backend_is_responsive()):
        if workbench_server.workbench_build(Settings.from_env().platform_root) is None:
            return {
                "status": "error",
                "code": "workbench_not_installed",
                "message": (
                    "This install has no built workbench. Reinstall as INSTALL.md describes, or in "
                    "a checkout run `npm ci` and `npm run build` in aieng-ui/frontend. All other tools work."
                ),
            }
        try:
            _BACKEND_URL = workbench_server.serve(app)
        except Exception as exc:  # noqa: BLE001 - reported to the agent
            return {"status": "error", "code": "workbench_start_failed", "message": f"{type(exc).__name__}: {exc}"}
    project_id = args.get("project_id")
    comparison = args.get("comparison")
    url = workbench_server.page_url(_BACKEND_URL, project_id, comparison)
    # Routes are fixed at app creation. A later build (or a healthy API)
    # doesn't mean the selected server actually serves the page.
    if not _workbench_page_available(url):
        return {
            "status": "error",
            "code": "workbench_unavailable",
            "message": (
                "The backend is not serving the workbench at /app/. Check the frontend build, "
                "then restart the configured backend or, for the embedded server, restart MCP."
            ),
        }
    wanted = args.get("open_browser")
    if project_id and not comparison and wanted is None and workbench_server.show_in_open_window(_BACKEND_URL, project_id):
        return {"status": "ok", "url": url, "browser_opened": False, "shown_in_open_window": True}
    opened = wanted is not False and workbench_server.open_in_browser(url)
    return {"status": "ok", "url": url, "browser_opened": opened}


_BACKEND_HEALTH_TIMEOUT_SECONDS = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _workbench_page_available(url: str) -> bool:
    try:
        with urllib.request.build_opener(_NoRedirect).open(url, timeout=_BACKEND_HEALTH_TIMEOUT_SECONDS) as resp:
            return resp.status == 200 and resp.headers.get_content_type() == "text/html"
    except urllib.error.HTTPError as exc:
        exc.close()
        return False
    except OSError:
        return False


def _backend_is_responsive() -> bool:
    """Cheap liveness probe before committing to the long forward timeout.

    A *dead* backend refuses the connection and the forward already fails in
    ~2s. A *hung* one still holds the port open but never replies, so the
    forward blocks for its full 900s timeout and only then falls back — the
    agent sees ~15 minutes of silence for what should be an instant fallback.

    ``/api/health`` separates the two honestly: uvicorn serves it concurrently,
    so a backend that is merely *busy* with a long solver run still answers,
    while a hung or dead one does not.
    """
    try:
        with urllib.request.urlopen(
            f"{_BACKEND_URL}/api/health", timeout=_BACKEND_HEALTH_TIMEOUT_SECONDS
        ) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


class _BackendOffline(urllib.error.URLError):
    """Health check failed before any tool request was sent."""


def _forward_to_backend(tool_name: str, args: dict[str, Any]) -> Any:
    """POST the tool call to the running backend; return its JSON result.

    Raises urllib.error.URLError if the backend is unreachable so the caller
    can decide whether to fall back to in-process execution.
    """
    if not _backend_is_responsive():
        raise _BackendOffline(
            f"backend at {_BACKEND_URL} did not answer /api/health within "
            f"{_BACKEND_HEALTH_TIMEOUT_SECONDS}s"
        )
    url = f"{_BACKEND_URL}/api/agent/invoke-tool"
    body = json.dumps({"tool": tool_name, "input": args}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Generous timeout: a real solver run or build can take a while; the backend
    # streams progress to the UI meanwhile.
    with urllib.request.urlopen(req, timeout=900) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _coerce_result(value: Any) -> str:
    """Serialise tool return value to a JSON string for MCP text content.

    MCP tools return text content blocks. Runtime handlers return arbitrary
    Python objects (mostly dicts); JSON is the lossless representation that
    survives the agent's parser.
    """
    if isinstance(value, str):
        return value
    # Guide guards and paginated guides use runtime names internally.
    if isinstance(value, dict) and isinstance(call := value.get("next_call"), dict):
        if isinstance(tool := call.get("tool"), str):
            value = {**value, "next_call": {**call, "tool": tool.replace(".", "_")}}
    try:
        # No indentation: the agent parses JSON, it does not need it laid out.
        # Measured on 2026-11-05 trial transcripts, `indent=2` was ~30% of the
        # characters of a CAD/CAE tool response — context spent on whitespace.
        return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:
        return repr(value)


def _without_schema_defaults(schema: Any, names: bool = False) -> Any:
    """Drop schema entries that repeat a JSON Schema default or a generated title.

    An agent may read every tool definition at the start of a session. ``names`` marks a
    mapping whose keys are property or definition names, so a property called ``title`` stays.
    """
    if isinstance(schema, list):
        return [_without_schema_defaults(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    if names:
        return {key: _without_schema_defaults(value) for key, value in schema.items()}
    return {
        # Defaults, examples and allowed values are data, not schemas.
        key: value if key in ("default", "enum", "const", "examples", "example")
        else _without_schema_defaults(value, names=key in ("properties", "$defs"))
        for key, value in schema.items()
        if not (key == "title" and isinstance(value, str))
        and not (key == "additionalProperties" and value is True)
        and not (key == "default" and value is None)
    }


def _render_guide_tools(content: str, listed_tools: dict[str, str]) -> str:
    # Match whole dotted identifiers, excluding paths and allowing a sentence-final period.
    return re.sub(
        r"(?<![\w./\\-])\w+(?:\.\w+)+(?![\w/\\-]|\.\w)",
        lambda match: listed_tools.get(match[0], match[0]),
        content,
    )


def _finalize_result(value: Any) -> Any:
    """Convert a tool result into MCP content.

    If the result dict carries a ``thumbnail_png_base64`` field (rendered by
    ``cad.execute_build123d`` so the agent can *see* the geometry), strip it from
    the JSON text and return ``[text, Image]`` so the MCP client renders the
    thumbnail as an actual image rather than an opaque base64 blob. Otherwise
    return the plain JSON string.
    """
    if isinstance(value, dict) and value.get("thumbnail_png_base64"):
        import base64

        b64 = value.get("thumbnail_png_base64")
        rest = {k: v for k, v in value.items() if k != "thumbnail_png_base64"}
        text = _coerce_result(rest)
        try:
            image = Image(data=base64.b64decode(b64), format="png")
            return [text, image]
        except Exception:
            return text
    return _coerce_result(value)


_SERVER_DESCRIPTION = """\
aieng Workbench — CAD/CAE co-pilot for mechanical engineering: real build123d
(OpenCASCADE) geometry and CalculiX FEA, no API key needed.

Call aieng.agent_readme first. For imports (including STEP), opening .aieng
files or other package operations, pass include_package=true on that call.
The quickstart covers cad.*, cae.*, opt.* and postprocess.* by default.

For a build and simulation, load: aieng.create_project, cad.execute_build123d,
cad.edit_parameter, cae.setup_static, cae.run_simulation_pipeline. The loop:
build → setup once → pipeline → edit → pipeline again; each pipeline call returns
the bound setup, metrics, mesh accuracy and the change since the last run.

For a requested STEP simulation, cae.analyze_step imports, sets up, meshes,
solves and returns results in one call (approval needed).

cae.setup_static also covers buckling, vibration and temperature. Files come from
these tools, not Python: report.generate (PDF), cad.generate_drawing.

aieng.open_workbench shows the live 3D model in the user's browser. Offer it after
the first build. When the user says "this" or names no project, call
aieng.agent_context without project_id: it returns their screen.

When a part or analysis is finished, end your answer with ONE sentence: the next step
a check calls for (a finding to fix, an unconverged mesh, a sweep winner to use), or
else an offer, made once, of the file needed next: STEP, drawing, DXF flat pattern of
a bent sheet, or an Abaqus, Ansys or Nastran file of a solved analysis. If the user
already named the program, just make it. Tools: aieng.export_handoff;
aieng.convert_file for files on disk (flat pattern: cad.export_step first, ask for
the K factor).

CAD responses include a 4-view thumbnail: look at it. Set `.label` and
`.color = Color(r, g, b)` on parts. For a real product, character or vehicle,
call cad.set_reference_image first. For mechanical parts use canonical labels
(base_plate, rib, boss, flange, mounting_hole) and check with cad.critique.
"""


_MCP_DISCIPLINE_TEXT = """\
AIENG MCP-first workbench discipline

Use the workbench as a live CAD/CAE capability layer. Your agent is the brain;
the UI is the 3D viewer, spatial input surface, and audit/approval mirror.
MCP tool names replace dots with underscores: aieng.agent_readme becomes
aieng_agent_readme. Use the names returned by tools/list.

MANDATORY FIRST CALLS — these are REQUIRED, not optional. They establish the
operational contract and current project state:
1. aieng_agent_readme  (MUST be called before any other tool)
2. aieng_list_projects
3. aieng_agent_context { project_id }

Guide-read enforcement:
- Quickstart covers CAD, CAE, post-processing and topology optimization.
- For package tools add include_package=true or read aieng_guide {topic:"package"}.
- Skipping a required read returns code=guide_required before approval/execution.
- Reading topic "full" (or agent_readme detail="full") unlocks all categories.

Approval boundary:
- Tools advertised with [APPROVAL REQUIRED] mutate CAD/packages or execute
  external processes.
- In workbench-managed approval mode (AIENG_MCP_MANAGED_APPROVAL=1), this server
  routes gated tools through the backend approval broker so the live viewer's
  approval card is authoritative; unavailable approval fails safe.
- In client-managed approval mode, the MCP client must ask the human before
  invoking those tools.
- If AIENG_MCP_BLOCK_APPROVAL_TOOLS=1, this server rejects gated tools with
  code=approval_blocked before backend forwarding or in-process execution. This
  hard-block mode takes precedence over managed approval.

Pointer ergonomics:
- Treat @face, @edge, @feature, @part, and @artifact pointers as opaque IDs from
  the current workbench context. Copy them verbatim; do not invent IDs.
- If geometry changed after a pointer was copied, refresh agent_context or the
  topology map before applying loads, constraints, or localized edits.
- If a pointer cannot be resolved, ask for a new selection or report the target
  as unavailable instead of guessing a nearby face.

CAD discipline:
- Check cad.get_source before edits. Imported STEP with has_base=true supports
  mode='append' on previous_result even without editable parameters or Shape IR.
- Measure a cad.export_step path in cad.validate_subpart: import_step, print
  measurements, leave result unassigned. Do not re-import into the working project.
- Use cad.execute_build123d for create/add/remove geometry; declare dimensions
  as UPPER_SNAKE_CASE constants, set .label and .color on parts, bind final
  geometry to result, and omit exports.
- Use cad.edit_parameter for pure dimension changes when editable parameters
  exist; read regression_diff after the edit.
- Inspect the returned 4-view thumbnail (front/side/top/iso) and geometry_report;
  do fail-first review before adding more details.
- For engineering parts, use canonical labels (base_plate, mounting_hole, rib,
  boss, flange, interface_face) and call cad.critique.
- For standard parts (fasteners, nuts, washers, bearings, gears, threads, pipes,
  flanges) prefer bd_warehouse over primitive approximations — it is pre-bound in
  the cad.execute_build123d namespace as the modules fastener / bearing / gear /
  thread / pipe / flange / sprocket (e.g. fastener.SocketHeadCapScrew("M6-1",
  length=12, simple=True)); use simple=True unless real thread geometry is needed.

Industrial-design / manufacturability review:
- For brackets, fixtures, housings, and load-bearing interfaces, check minimum
  wall thickness, hole standards, ribs/bosses, floating parts, and edge/corner
  radii before claiming a design is ready.
- Use cad.critique for deterministic manufacturing findings. Treat it as a
  design-review assistant, not as production certification.
- For visual/product form work, explicitly compare the 4-view result against the
  stated reference or user intent and call out the biggest mismatches first.

CAE discipline:
- Never claim the solver ran unless cae.run_solver returned successful solver
  evidence.
- Inspect context/readiness first, patch setup only when needed, then call
  cae.prepare_solver_run, cae.generate_solver_input when the deck is missing,
  and only then cae.run_solver through the approval boundary.
- Report only evidence-backed stress/displacement values and state limitations.
"""


def _register_mcp_first_prompts_and_resources(mcp: FastMCP) -> None:
    """Expose portable MCP-first guidance for clients without local skills."""

    @mcp.prompt(
        name="aieng_mcp_first_onboarding",
        description="Start here: operate AIENG as a BYO-agent MCP-first CAD/CAE workbench.",
    )
    def aieng_mcp_first_onboarding() -> str:
        return (
            "You are driving the AIENG Workbench through MCP. Treat the UI as "
            "a live 3D viewer + spatial input surface. MANDATORY: call "
            "aieng.agent_readme FIRST for the current operational contract. Then "
            "call aieng.list_projects, then aieng.agent_context. Quickstart covers "
            "CAD and CAE; set include_package=true for mixed package tasks. Use "
            "@face/@edge/@feature/@artifact pointers verbatim and refresh context "
            "after topology-changing edits before reusing old face IDs. "
            "Respect [APPROVAL REQUIRED] tools; AIENG_MCP_MANAGED_APPROVAL=1 routes "
            "them through the workbench viewer approval card, while "
            "AIENG_MCP_BLOCK_APPROVAL_TOOLS=1 refuses them outright. Report only "
            "evidence from tool returns and package artifacts; never claim solver "
            "results unless solver execution evidence exists."
        )

    @mcp.prompt(
        name="aieng_cad_build_workflow",
        description="CAD build/edit workflow using the active cad.* MCP tools.",
    )
    def aieng_cad_build_workflow() -> str:
        return (
            "CAD workflow: call aieng.agent_context, then cad.get_source. For "
            "new geometry or geometric edits call cad.execute_build123d with build123d "
            "code that binds result, sets .label/.color, uses UPPER_SNAKE_CASE "
            "dimension constants, and omits exports. Use mode='append' only "
            "when cad.get_source reports has_base, including edits to imported STEP "
            "via previous_result. Inspect the 4-view thumbnail, "
            "geometry_report, named_parts, parts_added, symmetry, and gaps. For "
            "listed dimension changes prefer cad.edit_parameter and check "
            "regression_diff. For engineering parts, run cad.critique before "
            "claiming manufacturability."
        )

    @mcp.prompt(
        name="aieng_cae_simulation_workflow",
        description="CAE simulation workflow with preflight, approval, and evidence honesty.",
    )
    def aieng_cae_simulation_workflow() -> str:
        return (
            "CAE workflow: inspect aieng.agent_context/readiness first. Ensure "
            "material, loads, and constraints are explicit before solver work. "
            "Use cae.apply_setup_patch only for setup artifacts, then "
            "cae.prepare_solver_run. If the input deck is missing, call "
            "cae.generate_solver_input. Run cae.run_solver only after a "
            "successful preflight and only through the approval boundary. After "
            "solver execution, call cae.extract_solver_results, optionally "
            "cae.extract_field_regions, and postprocess.refresh_cae_summary. "
            "Never claim solver results unless solver evidence exists."
        )

    @mcp.resource(
        "aieng://guides/mcp-first-discipline",
        name="aieng_mcp_first_discipline",
        title="AIENG MCP-first discipline",
        description="Condensed CAD/CAE operating rules for BYO MCP agents.",
        mime_type="text/plain",
    )
    def aieng_mcp_first_discipline() -> str:
        return _MCP_DISCIPLINE_TEXT


_PERMISSION_TOOL_NAME = "request_approval"


def _permission_decision_deny(message: str) -> str:
    return json.dumps({"behavior": "deny", "message": message}, ensure_ascii=False)


def _mcp_hard_blocks_approval_tools() -> bool:
    """True when raw MCP calls to approval-gated tools must be rejected."""
    return os.environ.get("AIENG_MCP_BLOCK_APPROVAL_TOOLS") == "1"


def _approval_blocked_result(tool_name: str) -> dict[str, Any]:
    return {
        "status": "error",
        "code": "approval_blocked",
        "tool": tool_name,
        "message": (
            f"{tool_name} mutates project state. AIENG_MCP_BLOCK_APPROVAL_TOOLS=1 "
            "(inspection-only mode) is enabled, so this MCP server refuses "
            "CAD/CAE/package mutations — approval-gated or plan-boundary — "
            "instead of executing them."
        ),
    }


def _agentic_mode() -> bool:
    """True when this MCP server was spawned for an agentic session (Approach A).

    Set via the per-run MCP config env injected by ``claude_agent_session``. When
    off (e.g. the normal VSCode MCP client), gated tools are NOT intercepted here —
    that client uses its own approval UX.
    """
    return os.environ.get("AIENG_AGENTIC_PERMISSION_TOOL") == "1"


def _managed_approval_mode() -> bool:
    """True when a plain external MCP agent should route gated mutations through
    the **workbench** approval surface (server-enforced, shown in the live viewer)
    instead of relying on the connecting client's own permission UX.

    Opt-in per connection via ``AIENG_MCP_MANAGED_APPROVAL=1`` (set in the repo
    ``.mcp.json`` env, where a backend + viewer are expected). This is what makes
    the workbench the approval authority for any MCP agent — a user allow-listing
    the workbench tools in their client cannot bypass it. Requires the backend
    (broker + viewer) to be reachable; if not, the gated tool is denied (fail-safe).
    """
    return os.environ.get("AIENG_MCP_MANAGED_APPROVAL") == "1"


def _broker_approval_mode() -> bool:
    """Either approval mode that routes a gated tool through the backend broker."""
    return _agentic_mode() or _managed_approval_mode()


def _approval_notice() -> str:
    if _mcp_hard_blocks_approval_tools():
        return "Unavailable in inspection-only mode. Approval cannot override this block."
    if _broker_approval_mode():
        return "The workbench broker decides approval. Stop if it denies the call or is unavailable."
    if _elicit_approval_mode():
        return "The server requests approval through MCP elicitation. Stop if declined or unavailable."
    return "The trusted MCP client must prompt the human first."


def _elicit_approval_mode() -> bool:
    """True when gated mutations are approved via MCP client elicitation (#228).

    Opt-in per connection via ``AIENG_MCP_APPROVAL_MODE=elicit`` (CLI
    ``--approval-mode elicit``). This makes BYO / headless agents usable WITHOUT
    the workbench web viewer: the server asks the connecting client to prompt the
    human. If the client cannot show a prompt (no elicitation capability), the
    gated tool fails safe (deny). Broker modes take precedence when both are set.
    """
    return (
        os.environ.get(mcp_approval.ELICIT_APPROVAL_MODE_ENV) == mcp_approval.ELICIT_APPROVAL_MODE_VALUE
        and not _broker_approval_mode()
    )


def _apply_cli_runtime_options(
    *,
    backend_url: str | None = None,
    approval_mode: str = "inherit",
    data_dir: str | None = None,
    require_guides: bool | None = None,
    compact_surface: bool = False,
    experimental_tools: bool = False,
) -> None:
    """Apply console-script options before ``create_app()`` reads env vars."""
    global _BACKEND_URL

    if backend_url is not None:
        normalized = backend_url.rstrip("/")
        if normalized:
            os.environ["AIENG_BACKEND_URL"] = normalized
        else:
            os.environ.pop("AIENG_BACKEND_URL", None)
        _BACKEND_URL = normalized

    if data_dir:
        os.environ["AIENG_PLATFORM_DATA"] = str(Path(data_dir).expanduser().resolve())

    if require_guides is not None:
        os.environ["AIENG_MCP_REQUIRE_GUIDES"] = "1" if require_guides else "0"

    if compact_surface:
        os.environ["AIENG_MCP_COMPACT_SURFACE"] = "1"

    if experimental_tools:
        os.environ["AIENG_MCP_EXPERIMENTAL_TOOLS"] = "1"

    if approval_mode == "inherit":
        return
    os.environ.pop("AIENG_MCP_MANAGED_APPROVAL", None)
    os.environ.pop("AIENG_MCP_BLOCK_APPROVAL_TOOLS", None)
    os.environ.pop(mcp_approval.ELICIT_APPROVAL_MODE_ENV, None)
    if approval_mode == "managed":
        os.environ["AIENG_MCP_MANAGED_APPROVAL"] = "1"
    elif approval_mode == "block":
        os.environ["AIENG_MCP_BLOCK_APPROVAL_TOOLS"] = "1"
    elif approval_mode == "elicit":
        os.environ[mcp_approval.ELICIT_APPROVAL_MODE_ENV] = mcp_approval.ELICIT_APPROVAL_MODE_VALUE
    elif approval_mode != "client":
        raise ValueError(f"unsupported approval mode: {approval_mode}")


def _agentic_permission_decision(
    tool_name: str, tool_input: dict[str, Any], *, managed_session: str | None = None,
) -> dict[str, Any]:
    """Block on the backend approval broker for a gated tool; return the decision.

    Returns the Claude permission contract dict:
        {"behavior": "allow", "updatedInput": {...}} | {"behavior": "deny", "message": "..."}
    Fail-safe: any backend/transport error returns DENY — a gated mutation is never
    auto-allowed when the approval UI is unreachable.
    """
    import time as _time

    deny = {"behavior": "deny", "message": "approval unavailable; refusing to auto-allow."}
    if not _BACKEND_URL:
        return deny
    # Managed-approval mode (plain external MCP agent): the agent has no autopilot
    # run/session, so scope the approval to the project named in the tool input —
    # that is what the workbench viewer filters on to render the prompt.
    project_id = tool_input.get("project_id") if isinstance(tool_input, dict) else None
    body = {
        "tool_name": tool_name,
        "input": tool_input,
        "run_id": os.environ.get("AIENG_AUTOPILOT_RUN_ID"),
        "project_id": project_id or os.environ.get("AIENG_AUTOPILOT_PROJECT_ID"),
        "session_id": os.environ.get("AIENG_AUTOPILOT_SESSION_ID"),
    }

    def _post(path: str, data: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{_BACKEND_URL}{path}",
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get(path: str, timeout: int = 30) -> dict[str, Any]:
        with urllib.request.urlopen(f"{_BACKEND_URL}{path}", timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # Pre-flight: an approval request can only be resolved by a connected
    # approval surface (a workbench viewer). If none is listening, creating the
    # request would block to AIENG_AGENTIC_APPROVAL_TIMEOUT_SECONDS (~15 min)
    # with nobody able to answer — a silent stall on the very first gated call
    # in a headless / BYO-agent session. Detect that up front and fail fast with
    # a clear, structured signal. (The gate is NOT bypassed — the tool still does
    # not run.) A failed pre-flight is non-fatal: fall through to _post, which
    # fail-safe denies if the backend itself is unreachable.
    try:
        surface = _get("/api/agent/agentic/approval-surface", timeout=10)
    except Exception as exc:
        logger.warning("approval surface pre-flight failed for %s: %s", tool_name, exc)
        surface = None
    if isinstance(surface, dict) and surface.get("available") is False:
        return {
            "behavior": "deny",
            "code": "approval_surface_unavailable",
            "message": (
                "Approval is required for this tool, but no workbench approval "
                "surface is connected — no viewer is listening to approve, so the "
                "request cannot be answered. Open the workbench UI to approve, or "
                "run the MCP server with --approval-mode client (let your own agent "
                "prompt for approval) or --approval-mode block. The tool was NOT "
                "executed; re-run it once an approval surface is available."
            ),
            "recoverable": True,
        }

    try:
        total_timeout = max(30, int(os.environ.get("AIENG_AGENTIC_APPROVAL_TIMEOUT_SECONDS", "900")))
    except ValueError:
        total_timeout = 900
    deadline = _time.monotonic() + total_timeout
    if managed_session and isinstance(surface, dict) and surface.get("available") is True:
        body["managed_session"] = managed_session
        body["approval_deadline"] = _time.time() + total_timeout

    def _decision(response: dict[str, Any]) -> dict[str, Any]:
        decision = response.get("decision") or deny
        if response.get("scoped"):
            if not body.get("managed_session") or _time.monotonic() >= deadline:
                return deny
            return {**decision, "scoped": True}
        return decision

    try:
        created = _post("/api/agent/agentic/permission", body)
    except Exception as exc:  # backend unreachable / error → fail safe
        logger.warning("approval bridge create failed for %s: %s", tool_name, exc)
        return deny
    if created.get("status") == "resolved":
        return _decision(created)
    permission_id = created.get("permission_id")
    if not permission_id:
        return deny
    # Long-poll: each GET blocks up to ~20s server-side, so we wait quietly for
    # the user instead of spamming the endpoint every 1.5s.
    while _time.monotonic() < deadline:
        try:
            status = _get(f"/api/agent/agentic/permission/{permission_id}?wait=20", timeout=25)
        except Exception as exc:
            logger.warning("approval bridge poll failed for %s: %s", tool_name, exc)
            _time.sleep(2.0)
            continue
        if status.get("status") == "resolved":
            return _decision(status)
    return {
        "behavior": "deny",
        "message": (
            "Approval timed out (the user did not respond within the timeout window). "
            "The tool was NOT executed. To try again, simply re-run the same tool call — "
            "a new approval request will be surfaced in the workbench UI."
        ),
        "recoverable": True,
    }


def _client_supports_elicitation(ctx: Any) -> bool:
    """Best-effort check that the connected client can show an approval prompt.

    Returns False (→ fail-safe deny) on any uncertainty: no context, no session,
    or the client did not advertise the MCP ``elicitation`` capability.
    """
    try:
        from mcp.types import ClientCapabilities, ElicitationCapability

        session = ctx.request_context.session
        return bool(
            session.check_client_capability(
                ClientCapabilities(elicitation=ElicitationCapability())
            )
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("elicitation capability check failed: %s", exc)
        return False


async def _elicit_permission_decision(
    tool_name: str, tool_input: dict[str, Any], *, ctx: Any | None = None
) -> dict[str, Any]:
    """Approve a gated tool by asking the connecting MCP client to prompt the user.

    Headless-friendly: needs no workbench viewer. Returns the permission contract
    ``{"behavior": "allow"|"deny", ...}``. Fail-safe: if there is no elicitation
    surface, or the prompt errors, the tool is DENIED — never auto-allowed.
    """
    if ctx is None or not _client_supports_elicitation(ctx):
        return mcp_approval.no_surface_deny(tool_name)
    is_plan = tool_name == "cad.confirm_modeling_plan"
    try:
        result = await ctx.elicit(
            message=mcp_approval.elicit_approval_message(tool_name, tool_input),
            schema=mcp_approval.ModelingPlanConfirmation if is_plan else mcp_approval.ApprovalConfirmation,
        )
    except Exception as exc:
        logger.warning("elicitation approval prompt failed for %s: %s", tool_name, exc)
        return {
            "behavior": "deny",
            "message": f"Approval prompt failed ({type(exc).__name__}); the tool was NOT executed.",
            "recoverable": True,
        }
    decision = mcp_approval.decision_from_elicitation(
        getattr(result, "action", "cancel"), getattr(result, "data", None)
    )
    if is_plan and decision["behavior"] == "deny":
        return {
            "behavior": "deny",
            "message": "Modeling plan not approved. Stop. Do not retry or edit CAD.",
        }
    return decision


def _request_approval_handler(**kwargs: Any) -> Any:
    """Optional ``--permission-prompt-tool`` bridge (kept for completeness).

    The PRIMARY enforcement is in the per-tool handler (see ``_make_handler``),
    which is independent of Claude's permission settings. This tool is no longer
    registered by default.
    """
    tool_name = str(kwargs.get("tool_name") or "")
    tool_input = kwargs.get("input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if not tool_name:
        return _permission_decision_deny("permission bridge: missing tool_name")
    return json.dumps(_agentic_permission_decision(tool_name, tool_input), ensure_ascii=False)


def _agent_skill_dirs() -> list[Path]:
    """Modeling/CAE *agent* skill dirs (aieng-agent-skills/skills/*/SKILL.md).

    Deliberately NOT the repo `.claude/skills/` (dev skills such as superpowers) —
    dev skills must not leak to connecting modeling/CAE agents. mcp_server.py lives
    at aieng-ui/backend/app/, so the repo root is parents[3].
    """
    root = Path(__file__).resolve().parents[3]
    skills_root = root / "aieng-agent-skills" / "skills"
    if not skills_root.is_dir():
        return []
    return sorted(d for d in skills_root.iterdir() if (d / "SKILL.md").is_file())


def _parse_skill_frontmatter(text: str) -> tuple[str | None, str | None, str]:
    """Best-effort parse of a SKILL.md: return (name, description, body).

    Avoids a YAML dependency — reads the leading ``---`` frontmatter block for
    ``name:`` / ``description:`` and returns the remaining markdown as the body.
    """
    name: str | None = None
    description: str | None = None
    body = text
    if text.lstrip().startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            frontmatter, body = parts[1], parts[2]
            for line in frontmatter.splitlines():
                stripped = line.strip()
                lowered = stripped.lower()
                if name is None and lowered.startswith("name:"):
                    name = stripped.split(":", 1)[1].strip().strip("\"'")
                elif description is None and lowered.startswith("description:"):
                    description = stripped.split(":", 1)[1].strip().strip("\"'")
    return name, description, body.strip()


def _register_agent_skill_prompts(mcp: FastMCP) -> None:
    """Expose the modeling/CAE agent skills as MCP **prompts**.

    This is how the workbench's CAD/CAE discipline reaches ANY connecting MCP
    client (portable, client-agnostic) — the MCP-first answer to "skill discovery"
    that keeps *agent* skills separate from *dev* skills (the latter stay in
    `.claude/skills/` and are never registered here). A connecting agent can list
    and pull e.g. ``aieng-cad-authoring`` to load the authoring playbook on demand.
    Read-only; always registered.
    """
    from .mcp_sdk_compat import Prompt
    for skill_dir in _agent_skill_dirs():
        try:
            text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        except Exception:  # pragma: no cover - unreadable skill file
            continue
        fm_name, fm_desc, body = _parse_skill_frontmatter(text)
        prompt_name = fm_name or skill_dir.name
        description = fm_desc or f"aieng workbench skill: {prompt_name}"
        content = body or text

        def _make_skill_fn(payload: str):
            def _skill_prompt() -> str:
                return payload
            return _skill_prompt

        try:
            mcp.add_prompt(Prompt.from_function(_make_skill_fn(content), name=prompt_name, description=description))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("failed to register agent skill prompt %s: %s", prompt_name, exc)


def _register_permission_tool(mcp: FastMCP) -> None:
    """Register the agentic-session permission bridge tool.

    Gated behind ``AIENG_AGENTIC_PERMISSION_TOOL=1`` (set by the session driver)
    so normal MCP usage (e.g. the VSCode client) never sees this internal tool.
    """
    if os.environ.get("AIENG_AGENTIC_PERMISSION_TOOL") != "1":
        return
    schema = {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string", "description": "Name of the tool the agent wants to run."},
            "input": {"type": "object", "description": "Proposed tool input.", "additionalProperties": True},
            "tool_use_id": {"type": "string"},
        },
        "required": ["tool_name", "input"],
        "additionalProperties": True,
    }
    description = (
        "Approval bridge: decides whether a gated workbench tool may run. Returns "
        "{\"behavior\":\"allow\"|\"deny\"}. Used as Claude Code's permission-prompt-tool."
    )
    handler = _request_approval_handler
    handler.__name__ = _PERMISSION_TOOL_NAME
    handler.__doc__ = description
    mcp.add_tool(handler, name=_PERMISSION_TOOL_NAME, description=description, structured_output=False, annotations=None)
    tool_obj = mcp._tool_manager._tools.get(_PERMISSION_TOOL_NAME)  # type: ignore[attr-defined]
    if tool_obj is not None:
        tool_obj.parameters = schema
        tool_obj.fn_metadata = FuncMetadata(arg_model=_PassthroughArgModel)


def _set_registration_signature(handler: Any, schema: dict[str, Any]) -> None:
    """Expose named schema fields instead of **kwargs (deprecated in MCP 2.4)."""
    signature = inspect.signature(handler, eval_str=True)
    # Keep the annotated context parameter for SDK injection. JSON-only names
    # still travel through the curated schema and passthrough model.
    params = [p for p in signature.parameters.values() if p.kind != inspect.Parameter.VAR_KEYWORD]
    required = schema.get("required", ())
    for name in schema.get("properties", {}):
        if not name.isidentifier() or keyword.iskeyword(name) or name.startswith("_"):
            continue
        if any(p.name == name for p in params):
            continue
        default = inspect.Parameter.empty if name in required else None
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=Any))
    handler.__signature__ = signature.replace(parameters=params)


def _server_instructions(experimental_tools: bool, *, cad_surface: bool = False) -> str:
    if cad_surface:
        return (
            "CAD-only editing. Call aieng_agent_readme first. Guides cover the full "
            "workbench; only tools returned by tools/list are available here."
        )
    if experimental_tools:
        return _SERVER_DESCRIPTION
    return _SERVER_DESCRIPTION + "\n" + mcp_tool_surface.EXPERIMENTAL_TOOLS_HINT + "\n"


def _build_mcp_server(
    name: str = "aieng-workbench",
    *,
    compact_surface: bool | None = None,
    cad_surface: bool = False,
    experimental_tools: bool | None = None,
    managed_session: str | None = None,
) -> FastMCP:
    """Instantiate FastMCP and register runtime tools from the workbench.

    Side effect: triggers ``create_app()`` so the runtime tool registry is
    populated before we read it. ``aieng.open_workbench`` serves that app.

    Args:
        compact_surface: If True, expose only the curated subset of tools for
            clients with a small active-tool budget (e.g. Cursor). If None,
            the value is read from ``AIENG_MCP_COMPACT_SURFACE``.
        cad_surface: Expose only everyday CAD tools, overriding environment defaults.
        experimental_tools: If True, also list the experimental tools in
            ``mcp_tool_surface.EXPERIMENTAL_MCP_TOOLS``. If None, the value is
            read from ``AIENG_MCP_EXPERIMENTAL_TOOLS``.
    """
    if compact_surface is None:
        compact_surface = mcp_tool_surface.compact_surface_enabled()
    if experimental_tools is None:
        experimental_tools = mcp_tool_surface.experimental_tools_enabled()
    # Import lazily so module-load doesn't pay for FastAPI when only the
    # registry shape is needed (e.g. in tests that don't need a server).
    from .app_factory import create_app
    from . import runtime as _rt

    app = create_app()  # populates runtime._REGISTRY
    tool_defs = _rt.list_tools_for_mcp()
    if not experimental_tools:
        tool_defs = [t for t in tool_defs if not mcp_tool_surface.is_experimental_mcp_tool(t["name"])]
    if cad_surface:
        tool_defs = [t for t in tool_defs if t["name"] in mcp_tool_surface.CAD_MCP_TOOLS]
    elif compact_surface:
        tool_defs = [t for t in tool_defs if mcp_tool_surface.is_essential_mcp_tool(t["name"])]
    desktop = None
    if document := os.environ.get("AIENG_FREECAD_DOCUMENT"):
        from .freecad_desktop import Desktop
        from .runtime_tool_schemas import TOOL_SCHEMAS

        desktop = Desktop(document)
        tool_defs.append(dict(
            name="cad.document_dimension", requires_approval=True,
            description="FreeCAD desktop copy: {} opens or checks status. Edit once: session, object, property, mm. Save as new file.",
            input_schema=TOOL_SCHEMAS["cad.document_dimension"],
        ))
    listed_tools = {t["name"]: t["name"].replace(".", "_") for t in tool_defs}

    instructions = _server_instructions(experimental_tools, cad_surface=cad_surface)
    if "cad.validate_subpart" in listed_tools:
        instructions += (
            "\nEdit preview: aieng.agent_readme with include_package=true, then aieng.create_project "
            "and aieng.convert with absolute sourcePath for a new STEP or .aieng file. "
            "In cad.validate_subpart with project_id and thumbnail=true, start from the saved model: "
            "for an edited .aieng use generated_step(sha256) from aieng.inspect_package face_query "
            "step_member=generated. Never reconstruct prior edits from the original. For a fresh STEP "
            "use imported_step from cad.get_source. Compare without saving the edit or solving.\n"
        )
    mcp = FastMCP(name, instructions=_render_guide_tools(instructions, listed_tools))
    _register_mcp_first_prompts_and_resources(mcp)
    read_guide_topics: set[str] = set()

    # Onboarding tools first — agents see these at the top of the tool list
    # and are more likely to call them before attempting other operations.
    _ONBOARDING_FIRST = ("aieng.agent_readme", "aieng.guide", "aieng.list_projects", "aieng.agent_context")
    tool_defs = sorted(
        tool_defs,
        key=lambda t: (0 if t["name"] in _ONBOARDING_FIRST else 1, t["name"]),
    )

    for tool_def in tool_defs:
        tool_name = tool_def["name"]
        # MCP protocol name: dots are not valid in function names for many API
        # providers (e.g. Kimi, OpenAI). Replace with underscores for the
        # external-facing name; internal routing still uses the dotted name.
        mcp_name = listed_tools[tool_name]
        description = tool_def.get("description") or tool_name
        if tool_def.get("requires_approval"):
            description = description.removeprefix("[APPROVAL REQUIRED] ")
        topic = _required_guide_topic(tool_name)
        if topic and _guide_guard_enabled():
            description = f"[Requires guide: {topic}] If needed: aieng_guide once per session. {description}"
        if tool_def.get("requires_approval"):
            description = f"[APPROVAL REQUIRED] {description}\n\n{_approval_notice()}"
        input_schema = tool_def.get("input_schema") or {
            "type": "object",
            "additionalProperties": True,
        }

        def _make_handler(
            name_: str, schema: dict[str, Any], requires_approval: bool = False, *, is_mutation: bool = False,
        ):
            def _preflight(args: dict[str, Any]) -> tuple[Any | None, dict[str, Any]]:
                """Guide-guard + inspection-only block.

                Returns ``(early_result_or_None, args)``; a non-None early result
                must be returned to the client immediately (no execution).
                """
                if name_ in _COMPACT_BY_DEFAULT_TOOLS and "response_detail" not in args:
                    args = {**args, "response_detail": "compact"}

                required_topic = _required_guide_topic(name_)
                if (
                    _guide_guard_enabled()
                    and required_topic is not None
                    and required_topic not in read_guide_topics
                ):
                    text = _coerce_result(_guide_required_result(name_, required_topic, read_guide_topics))
                    return CallToolResult(content=[TextContent(type="text", text=text)], isError=True), args

                # Inspection-only mode blocks ANY mutating tool, not only the
                # approval-gated ones. CAD authoring/edit tools are
                # requires_approval=False (approval lives at the modeling-plan
                # boundary) but still mutate the package, so gate on is_mutation
                # too — otherwise block mode would silently let CAD edits run.
                if (requires_approval or is_mutation) and _mcp_hard_blocks_approval_tools():
                    return _coerce_result(_approval_blocked_result(name_)), args

                args, unknown = check_inputs(name_, args, schema)
                if unknown is not None:
                    return CallToolResult(
                        content=[TextContent(type="text", text=_coerce_result(unknown))], isError=True), args
                return None, args

            def _apply_decision(decision: dict[str, Any], args: dict[str, Any]) -> tuple[Any | None, dict[str, Any]]:
                """Turn an approval decision into ``(error_result_or_None, args)``."""
                if decision.get("behavior") != "allow":
                    error: dict[str, Any] = {
                        "status": "error",
                        "code": decision.get("code") or "approval_denied",
                        "message": decision.get("message") or "Approval was denied.",
                    }
                    if decision.get("recoverable"):
                        error["recoverable"] = True
                    return _coerce_result(error), args
                updated = decision.get("updatedInput")
                if isinstance(updated, dict) and updated:
                    args = updated
                return None, args

            def _finish(value: Any) -> Any:
                if name_ == "aieng.agent_context" and isinstance(value, dict):
                    actions = value.get("available_actions")
                    if isinstance(actions, list):
                        value = {**value, "available_actions": [
                            action for action in actions if action.get("tool_hint") in listed_tools
                        ]}
                if (
                    name_ == "aieng.create_project"
                    and isinstance(value, dict)
                    and value.get("status") == "empty"
                    and value.get("id")
                    and _guide_guard_enabled()
                    and "package" not in read_guide_topics
                ):
                    value = {
                        **value,
                        "import_hint": 'If importing a file, call aieng_guide {"topic":"package"} before aieng_convert.',
                    }
                # Record only successfully served guides, never attempted reads.
                if (
                    name_ in {"aieng.guide", "aieng.agent_readme"}
                    and isinstance(value, dict)
                    and value.get("status") != "error"
                    and value.get("content")
                ):
                    from . import agent_guides

                    if value.get("mode") in ("quickstart", "topic") and isinstance(value["content"], str):
                        value = {**value, "content": _render_guide_tools(value["content"], listed_tools)}
                    if value.get("mode") == "full" and value.get("part") == 1:
                        read_guide_topics.update(agent_guides.TOPIC_SECTIONS)
                    elif value.get("mode") == "quickstart":
                        read_guide_topics.update(agent_guides.QUICKSTART_CONTRACT_TOPICS)
                        # A stale backend may ignore the opt-in. Credit only what it served.
                        if name_ == "aieng.agent_readme" and value.get("include_package") is True:
                            read_guide_topics.add("package")
                    elif value.get("mode") == "topic" and value.get("topic") in agent_guides.TOPIC_SECTIONS:
                        read_guide_topics.add(value["topic"])
                if isinstance(value, dict):
                    from .mcp_reply import without_empty, without_repeats

                    value = without_repeats(value)
                    if name_ == "aieng.agent_context":
                        # Top-level lists stay: agents read `warnings` without checking for the key.
                        value = {key: without_empty(item) for key, item in value.items()}
                return _finalize_result(value)

            def _execute(args: dict[str, Any], scoped: bool) -> Any:
                if name_ == "aieng.open_workbench":
                    return _coerce_result(_open_workbench(app, args))
                if name_ == "cad.document_dimension" and desktop is not None:
                    if scoped:
                        return _coerce_result({"status": "error", "code": "local_approval_required"})
                    return _finish(desktop(args))
                local_point = name_ == "cae.extract_solver_results" and "point_query" in args
                if scoped or (_BACKEND_URL and not local_point):
                    try:
                        return _finish(_forward_to_backend(name_, args))
                    except Exception as exc:
                        # Never replay a possibly committed edit, or bypass a backend denial.
                        offline = isinstance(exc, _BackendOffline)
                        if (scoped or name_ == "cad.edit_parameters" or isinstance(exc, urllib.error.HTTPError)
                                or (is_mutation and not offline)):
                            return _coerce_result({"status": "error", "code": "forward_failed", "message": str(exc)})
                        logger.warning("Backend unavailable for %s (%s); running locally", name_, exc)
                try:
                    result = app.state.invoke_local_tool(name_, args)
                except KeyError as exc:
                    return _coerce_result({"status": "error", "code": "tool_not_found", "message": str(exc)})
                except Exception as exc:  # pragma: no cover - propagated to client
                    logger.exception("tool %s raised", name_)
                    return _coerce_result({"status": "error", "code": "tool_exception", "message": f"{type(exc).__name__}: {exc}"})
                return _finish(result)

            def _execute_serialized(args: dict[str, Any], scoped: bool) -> Any:
                """Run the tool, serializing mutations that touch the same project.

                Off the event loop every tool runs concurrently, so two writes to
                the same `.aieng` package could interleave and corrupt it. The
                single-threaded loop used to provide that exclusion as a side
                effect; now it is explicit, and scoped per project so unrelated
                projects still proceed in parallel.
                """
                _native_stack_loaded.wait()
                if not is_mutation:
                    return _execute(args, scoped)
                key = str(
                    args.get("project_id")
                    or args.get("packagePath")
                    or args.get("package_path")
                    or ""
                ).strip()
                if not key:
                    return _execute(args, scoped)
                with _project_mutation_lock(key):
                    return _execute(args, scoped)

            async def _execute_off_loop(args: dict[str, Any], scoped: bool = False) -> Any:
                """Hand the (synchronous) tool body to a worker thread.

                Tool bodies are blocking — a build123d subprocess, a CalculiX run,
                a package rewrite. Running them inline froze the whole JSON-RPC
                loop: measured 2026-08-11, a trivial `aieng.list_projects` sent
                two seconds into a 12-second build waited 14.1 s and was answered
                only when the build finished. A client that pings for liveness
                during a long CAD or solver call had every reason to think the
                server had died.
                """
                return await anyio.to_thread.run_sync(
                    _execute_serialized, args, scoped, limiter=_tool_thread_limiter()
                )

            # Approach A approval gate: a gated tool must pause for approval BEFORE
            # executing. Enforced here (server-side), independent of the client's
            # own permission settings — a user allow-listing the workbench tools
            # cannot bypass the workbench's own approval policy.
            async def _handler(**kwargs: Any) -> Any:
                early, args = _preflight(dict(kwargs))
                if early is not None:
                    return early
                decision = {}
                if requires_approval and _broker_approval_mode():
                    if managed_session and _managed_approval_mode() and not _agentic_mode():
                        decision = _agentic_permission_decision(name_, args, managed_session=managed_session)
                    else:
                        decision = _agentic_permission_decision(name_, args)
                    err, args = _apply_decision(decision, args)
                    if err is not None:
                        return err
                return await _execute_off_loop(args, decision.get("scoped", False))

            async def _handler_elicit(ctx: Context | None = None, **kwargs: Any) -> Any:
                # Headless approval (#228): ask the connecting client to prompt the
                # user via MCP elicitation; no workbench viewer required.
                #
                # `ctx` is injected by the SDK: both majors detect a parameter
                # annotated with `Context` and pass the live request context in
                # (`Tool.context_kwarg`). 1.x also offered `mcp.get_context()`
                # from a contextvar; 2.x removed it, so this is the portable
                # spelling — and the honest one, since the context belongs to the
                # request rather than to the server.
                early, args = _preflight(dict(kwargs))
                if early is not None:
                    return early
                if requires_approval:
                    decision = await _elicit_permission_decision(name_, args, ctx=ctx)
                    err, args = _apply_decision(decision, args)
                    if err is not None:
                        return err
                return await _execute_off_loop(args)

            chosen = _handler_elicit if _elicit_approval_mode() else _handler
            chosen.__name__ = name_.replace(".", "_")
            chosen.__doc__ = description
            _set_registration_signature(chosen, schema)
            return chosen

        # Publish standard MCP safety hints in addition to the human-readable
        # approval marker. Client-managed mode relies on the connecting agent's
        # permission UX, and capable clients use these annotations to distinguish
        # read-only inspection from package/geometry/solver mutations.
        annotations = ToolAnnotations(
            readOnlyHint=bool(tool_def.get("read_only")),
            destructiveHint=bool(tool_def.get("destructive")),
            openWorldHint=False,  # idempotentHint is left out: false is its protocol default
        )
        mcp.add_tool(
            _make_handler(
                tool_name,
                input_schema,
                bool(tool_def.get("requires_approval")),
                is_mutation=not bool(tool_def.get("read_only", False)),
            ),
            name=mcp_name,
            description=description,
            structured_output=False,
            annotations=annotations,
        )
        # Keep the curated wire schema and passthrough dispatch independent
        # of the SDK's inferred model.
        tool_obj = mcp._tool_manager._tools.get(mcp_name)  # type: ignore[attr-defined]
        if tool_obj is not None:
            tool_obj.parameters = _without_schema_defaults(input_schema)
            tool_obj.fn_metadata = FuncMetadata(arg_model=_PassthroughArgModel)

    # Expose the modeling/CAE agent skills as MCP prompts so any connecting client
    # can pull the workbench discipline (dev skills in `.claude/skills/` are NOT
    # exposed). See `_register_agent_skill_prompts`.
    _register_agent_skill_prompts(mcp)
    # NOTE: the standalone `request_approval` permission-prompt tool is no longer
    # registered — approval is enforced per-tool in `_make_handler`, which cannot
    # be bypassed by a user's Claude permission allow-list. `_register_permission_tool`
    # / `_request_approval_handler` are retained for an optional future
    # `--permission-prompt-tool` path.
    return mcp


def _preload_native_runtime() -> None:
    """Import the heavy C-extension stack (numpy, build123d/OCP, gmsh).

    On Windows these imports never return while another thread blocks reading
    fd 0, as a stdio MCP server always does: each library's C runtime asks for
    the type of the inherited stdin pipe, and that call waits for the read.
    ``_reserve_stdin_for_protocol`` takes the pipe off fd 0, so the stack can
    load while the server already answers. Each import is best-effort: a missing
    optional dependency just means the corresponding tools degrade as they
    already do.

    Set AIENG_MCP_PRELOAD_NATIVE=0 to skip (faster startup when the server is
    only ever used against a live backend that does the real work).

    numpy and scipy each bundle an OpenBLAS that reserves memory per CPU thread
    when it loads: 1.5 GB of commit per server on 24 threads, and every agent
    session starts a server. Four threads cut that by two thirds without slowing
    topology optimization. The cap is lifted again after loading so solver and
    CAD subprocesses do not inherit it. An OPENBLAS_NUM_THREADS set by the
    operator wins.
    """
    raw = os.environ.get("AIENG_MCP_PRELOAD_NATIVE", "1").strip()
    if raw.lower() in {"0", "false", "no"}:
        logger.info("native-stack preload skipped (AIENG_MCP_PRELOAD_NATIVE=0)")
        return
    default_modules = ("numpy", "build123d", "gmsh")
    modules = default_modules if raw.lower() in {"1", "true", "yes", ""} else tuple(
        m.strip() for m in raw.split(",") if m.strip()
    )
    cap_blas = "OPENBLAS_NUM_THREADS" not in os.environ
    if cap_blas:
        os.environ["OPENBLAS_NUM_THREADS"] = "4"
    try:
        for module_name in modules:
            try:
                __import__(module_name)
                logger.info("preloaded %s", module_name)
            except Exception as exc:  # noqa: BLE001 - optional deps degrade honestly
                logger.info("preload of %s skipped: %s", module_name, exc)
    finally:
        if cap_blas:
            del os.environ["OPENBLAS_NUM_THREADS"]


# Clear only while the stack loads in the background; tool calls wait for it.
_native_stack_loaded = threading.Event()
_native_stack_loaded.set()


def _preload_native_runtime_in_background() -> None:
    """Load the native stack while the server already answers the client.

    build123d alone takes seconds, and clients drop a server that does not
    answer ``initialize`` in time.
    """
    _native_stack_loaded.clear()

    def load() -> None:
        try:
            _preload_native_runtime()
        finally:
            _native_stack_loaded.set()

    threading.Thread(target=load, name="native-preload", daemon=True).start()


def _reserve_stdin_for_protocol() -> None:
    """Give the JSON-RPC stream a private copy of stdin and point fd 0 at null.

    See ``_preload_native_runtime``: native libraries and child processes that
    look at fd 0 would otherwise wait for the client's next message.
    """
    protocol_fd = os.dup(0)
    null_fd = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null_fd, 0)
    os.close(null_fd)
    sys.stdin = io.TextIOWrapper(io.BufferedReader(io.FileIO(protocol_fd, "rb")), encoding="utf-8")


def _reserve_stdout_for_protocol() -> None:
    """Give the JSON-RPC stream a private copy of stdout and point fd 1 at stderr.

    Over stdio, stdout IS the protocol, and Python-side discipline (logging to
    stderr) does not reach native code: gmsh's 3D boundary recovery printf()s
    straight to fd 1, past ``General.Terminal = 0``. Measured on a 1018-face
    STEP part: 1402 lines of ``el1 = np = ...`` on stdout during one mesh, each
    an invalid JSON-RPC frame to the client. After this, anything written to
    fd 1 lands in stderr (the client's server log) and only the SDK, which
    binds ``sys.stdout.buffer`` when the stdio server starts, writes the
    protocol. Works whether gmsh was imported before or after.
    """
    sys.stdout.flush()
    protocol_fd = os.dup(1)
    os.dup2(sys.stderr.fileno(), 1)
    sys.stdout = io.TextIOWrapper(
        io.BufferedWriter(io.FileIO(protocol_fd, "wb")), encoding="utf-8", write_through=True)


def _run_doctor_cli(mcp: FastMCP, *, cad_surface: bool) -> int:
    """Print setup diagnostics to stdout and return an exit code (#229).

    Safe to print to stdout here — the stdio JSON-RPC protocol is not running in
    doctor mode (we exit before any transport starts).
    """
    from . import mcp_doctor
    from .config import Settings
    from .workbench_server import workbench_build

    def _http_get(url: str) -> Any:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    import importlib

    from .runtime_tool_registry import resolve_ccx_command

    def _failed_imports(names: Any) -> dict[str, str]:
        # Import for real: find_spec would pass a module whose native library cannot load.
        failed: dict[str, str] = {}
        for name in names:
            try:
                importlib.import_module(name)
            except Exception as exc:  # noqa: BLE001 - any load failure means unavailable
                failed[name] = f"{type(exc).__name__}: {exc}"
        return failed


    tool_count = len(mcp._tool_manager._tools)  # type: ignore[attr-defined]
    report = mcp_doctor.run_doctor(
        root=Path.cwd(),
        backend_url=_BACKEND_URL or os.environ.get("AIENG_BACKEND_URL"),
        tool_count=tool_count,
        http_get=_http_get,
        cad_surface=cad_surface,
        missing_modules=_failed_imports(mcp_doctor.CAD_MODULES if cad_surface else mcp_doctor.ANALYSIS_MODULES),
        ccx=None if cad_surface else resolve_ccx_command(),
        workbench=workbench_build(Settings.from_env().platform_root) is not None,
    )
    print(mcp_doctor.format_report(report))
    return 1 if report["overall"] == "fail" else 0


def _tool_schemas(args: argparse.Namespace) -> dict[str, Any]:
    import tempfile
    from unittest.mock import patch

    # Registration initializes a database, logs and runtime state. Never use
    # the operator's data directories for discovery.
    with tempfile.TemporaryDirectory() as root, patch.dict(
        os.environ, AIENG_PLATFORM_DATA=root, AIENG_RUNTIME_STATE_DIR=root
    ):
        try:
            server = _build_mcp_server(
                compact_surface=args.compact_tool_surface,
                cad_surface=args.cad_tool_surface,
                experimental_tools=args.experimental_tools or mcp_tool_surface.experimental_tools_enabled(),
            )
            return {
                tool.name: tool.model_dump(mode="json", by_alias=True, exclude_none=True)["inputSchema"]
                for tool in anyio.run(server.list_tools) if tool.name in args.tool_schema
            }
        finally:
            # Windows cannot remove an open backend log.
            log = logging.getLogger("app")
            for handler in list(log.handlers):
                if getattr(handler, "_aieng_managed", False):
                    log.removeHandler(handler)
                    handler.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aieng-workbench-mcp", description=__doc__.splitlines()[0])
    parser.add_argument(
        "--review-step", nargs=3, metavar=("OLD", "NEW", "REPORT"),
        help="Compare two local STEP files and check each for interference. Write one offline HTML file and exit.",
    )
    parser.add_argument("--http", action="store_true", help="Run over HTTP (SSE) instead of stdio.")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (only with --http).")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port (only with --http).")
    parser.add_argument(
        "--backend-url",
        default=None,
        help=(
            "Optional FastAPI backend URL for live viewer mode, e.g. "
            "http://127.0.0.1:8000. Omit for self-contained headless mode."
        ),
    )
    parser.add_argument(
        "--approval-mode",
        choices=["inherit", "client", "managed", "block", "elicit"],
        default="inherit",
        help=(
            "Approval policy for [APPROVAL REQUIRED] tools. inherit reads env; "
            "client advertises approval and trusts the MCP client; managed routes "
            "through the backend approval broker (needs the web viewer); elicit "
            "prompts the human via MCP client elicitation (headless-friendly, no "
            "viewer; fail-safe deny if the client can't prompt); block rejects "
            "gated tools."
        ),
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Directory for headless project/package/runtime data.",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help=(
            "Run setup diagnostics ('is everything wired?') and exit: check MCP "
            "config references aieng-workbench, the backend is reachable, and tools "
            "are available. Show fixes and exit with a nonzero code if a check fails."
        ),
    )
    guide_group = parser.add_mutually_exclusive_group()
    guide_group.add_argument(
        "--require-guides",
        action="store_true",
        default=None,
        help="Require aieng.guide reads before CAD/CAE/package tools.",
    )
    guide_group.add_argument(
        "--no-require-guides",
        action="store_false",
        dest="require_guides",
        help="Disable guide-read enforcement for scripted smoke checks.",
    )
    parser.add_argument(
        "--log-level",
        default="WARNING",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Server log level. stdio transport requires WARNING+ so logs don't corrupt the framed protocol.",
    )
    parser.add_argument(
        "--cad-tool-surface",
        action="store_true",
        help=(
            "List only everyday CAD tools: project setup, editing, validation, undo, "
            "STEP and drawings. Overrides surface environment settings; incompatible "
            "with --compact-tool-surface and --experimental-tools."
        ),
    )
    parser.add_argument(
        "--compact-tool-surface",
        action="store_true",
        help=(
            "List only frequently used tools for MCP "
            "clients with a small active-tool budget such as Cursor. The full tool "
            "surface remains the default."
        ),
    )
    parser.add_argument(
        "--experimental-tools",
        action="store_true",
        help=(
            "Also list experimental tools (design-study candidate loop, assembly "
            "IR, engineering templates, ai_preprocessing). Hidden by default."
        ),
    )
    parser.add_argument(
        "--tool-schema", action="extend", nargs="+", metavar="NAME",
        help="Print input schemas as JSON keyed by public MCP name (e.g. cad_get_source) and exit.",
    )
    args = parser.parse_args(argv)
    if args.review_step:
        if args.http or args.doctor or args.tool_schema or args.backend_url:
            parser.error("--review-step runs locally and cannot start a server or run diagnostics")
        if args.approval_mode == "block" or _mcp_hard_blocks_approval_tools():
            parser.error("Report writing is blocked by the approval policy")
        from .file_compare import review_step

        result = review_step(*args.review_step)
        print(json.dumps(result))
        return 0 if result["status"] == "completed" else 1
    if args.cad_tool_surface and (args.compact_tool_surface or args.experimental_tools):
        parser.error("--cad-tool-surface cannot be combined with --compact-tool-surface or --experimental-tools")
    if args.tool_schema:
        schemas = _tool_schemas(args)
        for name in args.tool_schema:
            if name not in schemas:
                parser.error(f"unknown or hidden MCP tool: {name}")
        print(json.dumps(schemas))
        return 0
    _apply_cli_runtime_options(
        backend_url=args.backend_url,
        approval_mode=args.approval_mode,
        data_dir=args.data_dir,
        require_guides=args.require_guides,
        compact_surface=args.compact_tool_surface,
        experimental_tools=args.experimental_tools,
    )

    # IMPORTANT: stdio is the wire — any stray print to stdout corrupts the
    # JSON-RPC frames. Route logging to stderr, which Claude Code surfaces
    # under the MCP server's status panel.
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        stream=sys.stderr,
        format="[mcp-server] %(levelname)s %(name)s: %(message)s",
    )

    # One private identity per stdio transport, never shared by SSE clients
    # or sourced from the MCP tool arguments / public activity session.
    session = secrets.token_hex(32) if not args.http and _managed_approval_mode() and not _agentic_mode() else None
    mcp = _build_mcp_server(
        compact_surface=args.compact_tool_surface, cad_surface=args.cad_tool_surface, managed_session=session
    )
    logger.info("registered %d tools", len(mcp._tool_manager._tools))  # type: ignore[attr-defined]

    if args.doctor:
        return _run_doctor_cli(mcp, cad_surface=args.cad_tool_surface)

    if args.http:
        _preload_native_runtime()
        # FastMCP's SSE app provides /sse + /messages.
        import uvicorn

        logger.warning("MCP server listening on http://%s:%d (SSE)", args.host, args.port)
        uvicorn.run(mcp.sse_app(), host=args.host, port=args.port, log_level=args.log_level.lower())
    else:
        # Default: stdio transport. FastMCP's blocking entry point.
        _reserve_stdin_for_protocol()
        _reserve_stdout_for_protocol()
        _preload_native_runtime_in_background()
        try:
            mcp.run("stdio")
        finally:
            from . import workbench_server

            served = workbench_server.is_running()
            workbench_server.stop()
            if session and _BACKEND_URL and not served:
                # Cleanup is best effort. Even after an abrupt exit the next
                # transport has a different identity and cannot use old grants.
                try:
                    req = urllib.request.Request(
                        f"{_BACKEND_URL}/api/agent/agentic/grants/close-session",
                        data=json.dumps({"managed_session": session}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=2):
                        pass
                except Exception:
                    logger.warning("Approval session cleanup unavailable; grants will expire.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
