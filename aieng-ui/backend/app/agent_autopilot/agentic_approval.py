"""Phase 2 of the VSCode-parity agentic web-chat path (Approach A).

The agentic session (``claude_agent_session.py``) lets Claude drive the workbench
MCP tools directly. Gated mutations (``cad.execute_build123d``, ``cae.run_solver``,
…) must still pause for UI approval — the agentic path must NEVER bypass approval.

Mechanism: Claude Code is launched with ``--permission-prompt-tool
mcp__aieng-workbench__request_approval``. When Claude wants to run a gated tool it
calls that MCP tool instead of running it; the MCP tool bridges to the backend,
which classifies the tool, emits an ``approval_requested`` event into the run
transcript (so the existing approval card renders), and blocks until the user
approves/denies via the UI. The decision is returned to Claude in the
permission-prompt-tool result contract::

    {"behavior": "allow", "updatedInput": {...}}
    {"behavior": "deny",  "message": "..."}

This module is pure + process-local and unit-testable without a live agent:
- name normalization (``mcp__server__cad_execute_build123d`` → ``cad.execute_build123d``)
- gated classification against the runtime registry's ``requires_approval`` flag
- the permission-prompt-tool result formatter
- :class:`PermissionBroker`, the thread-safe rendezvous the endpoints poll/resolve.

Design doc: ``aieng-ui/docs/web-chat-agentic-parity-plan.md``.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..config import PROJECT_ID

WORKBENCH_MCP_PREFIX = "mcp__aieng-workbench__"
GENERIC_MCP_PREFIX = "mcp__"


def strip_mcp_prefix(name: str) -> str:
    """Reduce a permission-prompt tool_name to the bare workbench tool name.

    Claude may pass ``mcp__aieng-workbench__cad_execute_build123d`` (fully
    qualified) or a bare ``cad_execute_build123d``. We normalize to the bare,
    server-local name (still underscore form).
    """
    n = name.strip()
    if n.startswith(WORKBENCH_MCP_PREFIX):
        return n[len(WORKBENCH_MCP_PREFIX):]
    if n.startswith(GENERIC_MCP_PREFIX):
        # mcp__<server>__<tool>
        rest = n[len(GENERIC_MCP_PREFIX):]
        parts = rest.split("__", 1)
        return parts[1] if len(parts) == 2 else rest
    return n


def build_approval_name_set(tool_defs: Iterable[dict[str, Any]]) -> set[str]:
    """Set of gated tool names in BOTH dotted and underscore forms.

    Single source of truth = the registry's ``requires_approval`` flag
    (``runtime.list_tools_for_mcp()``), so a newly-gated tool is covered
    automatically. We index both ``cad.execute_build123d`` and
    ``cad_execute_build123d`` since callers may present either.
    """
    gated: set[str] = set()
    for td in tool_defs:
        if not td.get("requires_approval"):
            continue
        name = str(td.get("name") or "")
        if not name:
            continue
        gated.add(name)
        gated.add(name.replace(".", "_"))
    return gated


def requires_approval(tool_name: str, approval_names: set[str]) -> bool:
    """True if the (possibly mcp-qualified) tool requires UI approval.

    ``approval_names`` already contains both dotted and underscore forms
    (see :func:`build_approval_name_set`), so a single membership test covers
    whichever form Claude presented — avoiding an ambiguous underscore→dot
    reversal for multi-underscore tool names.
    """
    return strip_mcp_prefix(tool_name) in approval_names


def resolve_registry_name(tool_name: str, tool_defs: Iterable[dict[str, Any]]) -> str:
    """Map a (possibly mcp-qualified / underscore) tool name to its dotted
    registry name for display/audit. Falls back to the bare name."""
    bare = strip_mcp_prefix(tool_name)
    for td in tool_defs:
        name = str(td.get("name") or "")
        if name == bare or name.replace(".", "_") == bare:
            return name
    return bare


def format_decision(*, allowed: bool, tool_input: dict[str, Any] | None = None, message: str | None = None) -> dict[str, Any]:
    """Permission-prompt-tool result contract consumed by Claude Code."""
    if allowed:
        return {"behavior": "allow", "updatedInput": dict(tool_input or {})}
    return {"behavior": "deny", "message": message or "Denied by the user in the workbench UI."}


SCOPE_TOOLS = ("cae.run_solver", "cae.run_simulation_pipeline", "cae.mesh_convergence")
SCOPE_SECONDS = 1800
MAX_CALLS = 8


def scope_eligible(name: str, args: dict[str, Any], project_id: str | None) -> bool:
    """Allow only canonical project-local inputs; a new runtime option must opt in here."""
    if not isinstance(project_id, str) or not PROJECT_ID.fullmatch(project_id) or args.get("project_id") != project_id:
        return False
    if name not in SCOPE_TOOLS:
        return False
    convergence = name == "cae.mesh_convergence"
    timeout_key = "timeout" if convergence else "timeout_seconds"
    timeout = args.get(timeout_key, 180)
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        return False
    allowed = {"project_id", timeout_key}
    if convergence:
        sizes = args.get("mesh_sizes", [])
        return (
            args.keys() <= allowed | {"mesh_sizes", "auto_order", "auto_local"}
            and all(type(args.get(k, False)) is bool for k in ("auto_order", "auto_local"))
            and isinstance(sizes, list)
            and ("mesh_sizes" not in args or (3 if args.get("auto_order") else 2) <= len(sizes) <= 6)
            and all(type(s) in (float, int) and 0 < s < float("inf") for s in sizes)
        )
    allowed.update(("run_id", "load_case_id", "overwrite"))
    for key in ("run_id", "load_case_id"):
        if key in args and (not isinstance(args[key], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args[key])):
            return False
    # Unlike the pipeline, run_solver defaults to replacing existing results.
    if args.get("overwrite", name == "cae.run_solver") is not False:
        return False
    if name == "cae.run_simulation_pipeline":
        size = args.get("mesh_size_mm", 1)
        return args.keys() <= allowed | {"mesh_size_mm"} and type(size) in (float, int) and 0 < size < float("inf")
    deck = args.get("input_deck_path")
    if not isinstance(deck, str):
        return False
    match = re.fullmatch(r"simulation/runs/([a-zA-Z0-9_-]{1,64})/solver_input\.inp", deck)
    flags = {"extract_results", "refresh_summary", "auto_import_evidence"}
    return (
        match is not None and args.get("run_id", match[1]) == match[1]
        and args.get("solver", "CalculiX") == "CalculiX"
        and args.keys() <= allowed | flags | {"solver", "input_deck_path"}
        and all(type(args.get(k, True)) is bool for k in flags)
    )


@dataclass
class _Grant:
    session: str
    project_id: str
    tools: list[str]
    remaining_calls: int
    expires_at: float


@dataclass
class _PendingPermission:
    permission_id: str
    run_id: str | None
    tool_name: str
    tool_input: dict[str, Any]
    created_at: float
    session: str | None = None
    deadline: float | None = None
    scoped: bool = False
    status: str = "pending"  # pending | allowed | denied
    message: str | None = None
    updated_input: dict[str, Any] | None = None
    # Set when resolved, so a long-poll GET can return immediately instead of the
    # caller hammering the endpoint every ~1.5s.
    resolved_event: threading.Event = field(default_factory=threading.Event)


class PermissionBroker:
    """Process-local rendezvous between the MCP permission tool and the UI.

    Lives in the backend process (the MCP server polls it over HTTP). Thread-safe.
    Intentionally simple: a workbench is effectively single-user; entries are
    short-lived and dropped once resolved+observed (or on TTL sweep).
    """

    def __init__(self, ttl_seconds: float = 1800.0) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingPermission] = {}
        self._grants: dict[str, _Grant] = {}
        self._ttl = ttl_seconds

    def create(
        self, *, run_id: str | None, tool_name: str, tool_input: dict[str, Any],
        session: str | None = None, project_id: str | None = None, deadline: float | None = None,
    ) -> _PendingPermission:
        eligible = (
            isinstance(session, str) and re.fullmatch("[0-9a-f]{64}", session)
            and not run_id and type(deadline) in (int, float) and time.time() < deadline < float("inf")
            and scope_eligible(tool_name, tool_input, project_id)
        )
        pid = uuid.uuid4().hex[:16]
        entry = _PendingPermission(
            permission_id=pid,
            run_id=run_id,
            tool_name=tool_name,
            tool_input=dict(tool_input or {}),
            created_at=time.time(),
            session=session if eligible else None,
            deadline=deadline if eligible else None,
        )
        with self._lock:
            self._sweep()
            if entry.session:
                for gid, grant in self._grants.items():
                    if grant.session == session and grant.project_id == project_id and tool_name in grant.tools:
                        grant.remaining_calls -= 1
                        if not grant.remaining_calls:
                            del self._grants[gid]
                        entry.status = "allowed"
                        entry.scoped = True
                        return entry
            self._pending[pid] = entry
        return entry

    def get(self, permission_id: str) -> _PendingPermission | None:
        with self._lock:
            self._sweep()
            return self._pending.get(permission_id)

    def wait(self, permission_id: str, timeout: float) -> _PendingPermission | None:
        """Block until the entry is resolved or ``timeout`` elapses (long-poll).

        Returns the entry regardless of whether it resolved in time (caller reads
        ``.status``). Returns None for an unknown id.
        """
        entry = self.get(permission_id)
        if entry is None:
            return None
        if entry.status == "pending" and timeout > 0:
            entry.resolved_event.wait(timeout=timeout)
        return self.get(permission_id)

    def resolve(
        self,
        permission_id: str,
        *,
        approved: bool,
        message: str | None = None,
        updated_input: dict[str, Any] | None = None,
        scope: dict[str, Any] | None = None,
        project_id: str | None = None,
    ) -> _PendingPermission | None:
        with self._lock:
            self._sweep()
            entry = self._pending.get(permission_id)
            if entry is None or entry.status != "pending":
                return None
            if scope is not None:
                tools = scope.get("tools")
                calls = scope.get("max_calls")
                target = entry.tool_input.get("project_id")
                if not (
                    approved is True and entry.session and updated_input is None
                    and (project_id is None or project_id == target)
                    and set(scope) == {"tools", "max_calls"}
                    and type(calls) is int and 1 <= calls <= MAX_CALLS
                    and isinstance(tools, list) and entry.tool_name in tools
                    and all(t in SCOPE_TOOLS for t in tools) and len(set(tools)) == len(tools)
                ):
                    raise ValueError("Invalid approval scope")
                entry.scoped = True
                if calls > 1:
                    self._grants[uuid.uuid4().hex] = _Grant(
                        entry.session, target, tools.copy(), calls - 1, time.time() + SCOPE_SECONDS
                    )
            entry.status = "allowed" if approved else "denied"
            entry.message = message
            entry.updated_input = updated_input
        entry.resolved_event.set()
        return entry

    def decision_for(self, entry: _PendingPermission) -> dict[str, Any]:
        if entry.status == "allowed":
            return format_decision(allowed=True, tool_input=entry.updated_input or entry.tool_input)
        return format_decision(allowed=False, message=entry.message)

    def take_scoped(self, permission_id: str) -> bool:
        """A scoped approval may be collected by a polling bridge only once."""
        with self._lock:
            self._sweep()
            return self._pending.pop(permission_id, None) is not None

    def grants(self, project_id: str) -> list[dict[str, Any]]:
        """Return display metadata only, never the private bridge identity."""
        with self._lock:
            self._sweep()
            return [
                {"id": gid, "project_id": project_id, "tools": g.tools.copy(),
                 "remaining_calls": g.remaining_calls, "expires_at": g.expires_at}
                for gid, g in self._grants.items() if g.project_id == project_id
            ]

    def revoke(self, grant_id: str, project_id: str) -> bool:
        """Stop future use without interrupting already approved calls."""
        with self._lock:
            self._sweep()
            grant = self._grants.get(grant_id)
            if not grant or grant.project_id != project_id:
                return False
            del self._grants[grant_id]
            return True

    def close_session(self, session: str) -> None:
        """Discard the bridge's grants and outstanding offers on stdio shutdown."""
        with self._lock:
            self._sweep(session)

    def _sweep(self, closing: str = "") -> None:
        # Called under the same lock as lookup/consumption.
        now = time.time()
        for pid, entry in list(self._pending.items()):
            if entry.session == closing or now >= entry.created_at + self._ttl or (entry.deadline and now >= entry.deadline):
                del self._pending[pid]
                entry.resolved_event.set()
        for gid, grant in list(self._grants.items()):
            if grant.session == closing or now >= grant.expires_at:
                del self._grants[gid]


__all__ = [
    "WORKBENCH_MCP_PREFIX",
    "PermissionBroker",
    "build_approval_name_set",
    "requires_approval",
    "resolve_registry_name",
    "strip_mcp_prefix",
    "format_decision",
]
