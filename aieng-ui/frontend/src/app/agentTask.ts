import type { PickedFace } from "../appTypes";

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
    const name = item.label === item.pointer || `@face:${item.label}` === item.pointer ? "" : ` ${item.label}`;
    return `- ${item.kind ? KIND[item.kind] : "face"}${name} ${item.pointer}${item.detail ? ` (${item.detail})` : ""}`;
  });
  const scope = task.selection.length ? CHANGE_SCOPES[task.scope] : CHANGE_SCOPES.model;
  return [
    `Goal: ${task.goal.trim()}`,
    `Project: ${task.projectName} (project_id: ${task.projectId})`,
    `Units: mm, N, MPa.${task.loadCase ? ` Load case: ${task.loadCase}.` : ""}`,
    objects.length ? `Selected objects:\n${objects.join("\n")}` : "Selected objects: none; whole model.",
    `Scope for authorized edits: ${scope}.`,
    ...(task.keepSetup ? ["Keep the loads, supports and material as they are."] : []),
    "At the start of each aieng-workbench MCP session, call aieng_agent_readme, then aieng_list_projects, "
      + "then aieng_agent_context with the project_id above. This ID identifies the project at copy time. Stop and clarify any mismatch.",
    "Follow the goal and required approvals. Confirm one plan before modeling. "
      + "If the goal requires analysis after edits, re-mesh, solve into a new run and compare results.",
    "For analysis, report completion, credibility, target compliance and missing evidence separately.",
  ].join("\n");
}
