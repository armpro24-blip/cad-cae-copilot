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
    objects.length ? `Selected objects:\n${objects.join("\n")}` : "Selected objects: none; the whole model is in scope.",
    `May change: ${scope}.`,
    ...(task.keepSetup ? ["Keep the loads, supports and material as they are."] : []),
    "How to work: use the aieng-workbench MCP tools, starting with aieng.agent_context. Confirm one modeling plan, "
      + "then work through it without asking again; tools with their own approval still ask. After a geometry change, "
      + "re-mesh and solve into a new run and compare the runs.",
    "Report separately whether the solve completed, how credible the numbers are, and whether the design targets are met. "
      + "Say what is missing instead of estimating it.",
  ].join("\n");
}
