import type { PickedFace } from "../appTypes";
import type { ModelRevision } from "./useEditDiff";

export const CHANGE_SCOPES = {
  selection: "Only the selection",
  adjacent: "Selection, plus parts that must follow",
  model: "Anything in the model",
} as const;
export type ChangeScope = keyof typeof CHANGE_SCOPES;

export type AgentTask = {
  projectId: string;
  projectName: string;
  goal: string;
  selection: PickedFace[];
  /** Supply only after checking the selection against the current geometry version. */
  selectionRevision?: Pick<ModelRevision, "projectId" | "geometryId" | "revisionId"> | null;
  scope: ChangeScope;
  keepSetup: boolean;
  loadCase: string | null;
};

const KIND: Record<NonNullable<PickedFace["kind"]>, string> = {
  part: "part", load: "load", support: "support", hotspot: "hot spot",
};

/** The text handed to the connected agent: goal, exact objects, units, load case and limits. */
export function agentTaskText(task: AgentTask): string {
  const objects = task.selection.map((item) => {
    // A face is described by its detail.
    const name = item.label === item.pointer || item.pointer.startsWith("@face:") ? "" : ` ${item.label}`;
    return `- ${item.kind ? KIND[item.kind] : "face"}${name} ${item.pointer}${item.detail ? ` (${item.detail})` : ""}`;
  });
  const scope = task.selection.length ? CHANGE_SCOPES[task.scope] : CHANGE_SCOPES.model;
  const revision = task.selectionRevision;
  const identity = revision?.projectId === task.projectId && revision.geometryId?.trim() && revision.revisionId?.trim()
    ? `geometry_id: ${revision.geometryId}, revision_id: ${revision.revisionId}`
    : "unverified";
  return [
    `Goal: ${task.goal.trim()}`,
    `Project: ${task.projectName} (project_id: ${task.projectId})`,
    `Units: mm, N, MPa.${task.loadCase ? ` Load case: ${task.loadCase}.` : ""}`,
    objects.length ? `Selected objects:\n${objects.join("\n")}` : "Selected objects: none; whole model.",
    ...(objects.length ? [`Selection at copy time: ${identity}.`] : []),
    `Scope for authorized edits: ${scope}.`,
    ...(task.keepSetup ? ["Keep the loads, supports and material as they are."] : []),
    "At the start of each aieng-workbench MCP session, call aieng_agent_readme, then aieng_list_projects, "
      + "then aieng_agent_context with the project_id above. This ID identifies the project at copy time. Stop and clarify any mismatch.",
    ...(objects.length ? [
      "Before resolving pointers, verify both geometry_id and revision_id against aieng_agent_context. "
      + "Stop and clarify stale, unverified or conflicting targets. Without a live selection, "
      + "matching explicit copied references may be checked for read-only measurement.",
    ] : []),
    "Follow the goal and required approvals. Confirm one plan before modeling changes. "
      + "An explicitly requested unsaved preview via read-only cad_validate_subpart (thumbnail=true) needs no plan confirmation and authorizes no changes. "
      + "If the goal requires analysis after edits, re-mesh, solve into a new run and compare results.",
    "For analysis, report completion, credibility, target compliance and missing evidence separately.",
  ].join("\n");
}
