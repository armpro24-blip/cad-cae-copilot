import type { AgentTranscriptEvent } from "./chatTranscript";

export type ApprovalScope = { tools: string[]; max_calls: number };
export type ActiveGrant = {
  id: string;
  project_id: string;
  tools: string[];
  remaining_calls: number;
  expires_at: number;
};

/**
 * MCP-first approval surface (issue #17).
 *
 * When an external MCP agent calls a gated tool, the workbench MCP server (in
 * managed-approval mode) blocks on the backend broker and emits an
 * `approval_requested` event into the live activity stream; the workbench viewer
 * renders a prompt and resolves it via `POST /api/agent/agentic/permission/{id}/resolve`.
 * This module is the pure projection of those events into the viewer's pending list.
 */
export type PendingApproval = {
  permissionId: string;
  toolName: string;
  projectId: string | null;
  explanation: string;
  codePreview: string | null;
  scopeOffer?: ApprovalScope;
};

// Only the managed broker can offer scope. Never infer eligibility from a tool name.
function readOffer(value: unknown, tool: string | null): ApprovalScope | undefined {
  if (!tool || !value || typeof value !== "object") return;
  const { tools, ttl_seconds, max_calls } = value as Record<string, unknown>;
  if (ttl_seconds !== 1800 || typeof max_calls !== "number" || !Number.isInteger(max_calls)
    || max_calls < 1 || max_calls > 8 || !Array.isArray(tools) || !tools.includes(tool)
    || !tools.every(name => typeof name === "string" && /^[\w.-]+$/.test(name))
    || new Set(tools).size !== tools.length) return;
  return { tools, max_calls };
}

function readPayload(event: AgentTranscriptEvent): Record<string, unknown> {
  const payload = (event as { payload?: unknown }).payload;
  return payload && typeof payload === "object" ? (payload as Record<string, unknown>) : {};
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

/**
 * Fold one `approval_requested` / `approval_resolved` event into the pending list.
 * Pure: returns a new array. `approval_requested` appends (deduped by permissionId);
 * `approval_resolved` removes. Any other event (or one without a permission id) is a no-op.
 */
export function applyApprovalEvent(
  current: PendingApproval[],
  event: AgentTranscriptEvent,
): PendingApproval[] {
  const payload = readPayload(event);
  const permissionId = str(payload.agentic_permission_id);
  if (!permissionId) return current;

  if (event.type === "approval_resolved") {
    return current.filter((item) => item.permissionId !== permissionId);
  }
  if (event.type === "approval_requested") {
    if (current.some((item) => item.permissionId === permissionId)) return current;
    const toolName = str(payload.tool_name);
    const eventProject = (event as { project_id?: unknown }).project_id;
    const projectId = str(eventProject) ?? str(payload.target_project_id);
    const certainProject = projectId?.trim() && (eventProject == null || eventProject === projectId)
      && (payload.target_project_id == null || payload.target_project_id === projectId);
    return [
      ...current,
      {
        permissionId,
        toolName: toolName ?? "tool",
        projectId,
        scopeOffer: certainProject ? readOffer(payload.scope_offer, toolName) : undefined,
        explanation: str(payload.explanation) ?? str((event as { content?: unknown }).content) ?? "",
        codePreview: str(payload.code_preview),
      },
    ];
  }
  return current;
}
