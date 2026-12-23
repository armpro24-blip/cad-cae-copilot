import type { AgentActivityEvent } from "../appUtils";
import type { RuntimeRun } from "../types";

export type FeedItem = {
  id: string;
  tool: string;
  /** "question": the tool stopped because it needs a decision. Nothing was done. */
  status: "running" | "ok" | "question" | "failed";
  startedAt: number | null;
  endedAt: number | null;
  message: string | null;
  code: string | null;
  remediation: string | null;
  codePreview: string | null;
};

const LIMIT = 100;

/** Fold one activity event into the feed. Newest call last; unrelated events are ignored. */
export function applyFeedEvent(items: FeedItem[], event: AgentActivityEvent, now = Date.now() / 1000): FeedItem[] {
  if (!event.tool || !["tool_started", "tool_completed", "tool_failed"].includes(event.type)) return items;
  const ts = event.ts ?? now;
  const id = event.call_id ?? `${event.tool}-${ts}`;
  const previous = items.find((item) => item.id === id);
  const base: FeedItem = previous ?? {
    id, tool: event.tool, status: "running", startedAt: null, endedAt: null,
    message: null, code: null, remediation: null, codePreview: null,
  };
  // A replayed start must not reopen a call that already finished.
  if (event.type === "tool_started" && previous) return items;
  const next: FeedItem = event.type === "tool_started"
    ? { ...base, startedAt: ts, codePreview: event.code_preview ?? null }
    : {
        ...base,
        // Tools also report refusals through tool_completed with a non-ok status.
        status: event.type === "tool_failed" || ["error", "failed", "refused"].includes(event.status ?? "") ? "failed"
          : event.status === "needs_user_input" ? "question" : "ok",
        endedAt: ts,
        message: event.message ?? event.error ?? null,
        code: event.code ?? null,
        remediation: event.remediation ?? null,
      };
  return previous ? items.map((item) => (item.id === id ? next : item)) : [...items, next].slice(-LIMIT);
}

/**
 * How a runtime run really ended. The runtime marks a run "completed" once its
 * tool returned, also when the tool returned an error (measured: a pipeline
 * without a solver came back "completed, 1/1 successful"), so the tool's own
 * status decides.
 */
export function runOutcome(run: RuntimeRun): { ok: boolean; message: string; code: string | null } {
  const outputs = (run.tool_results ?? []).map((result) => (result.output ?? {}) as Record<string, unknown>);
  const failed = outputs.find((output) => output.ok === false || ["error", "failed", "refused"].includes(String(output.status)));
  if (failed) {
    return { ok: false, message: String(failed.message ?? failed.status ?? "The tool reported an error."), code: failed.code ? String(failed.code) : null };
  }
  if (run.status !== "completed") return { ok: false, message: run.errors?.join("; ") || run.summary || run.status, code: null };
  const warnings = outputs.flatMap((output) => Array.isArray(output.warnings) ? output.warnings.map(String) : []);
  const solved = outputs.map((output) => output.run_id).filter(Boolean).join(", ");
  return { ok: true, message: [solved && `Finished ${solved}.`, ...warnings].filter(Boolean).join(" ") || run.summary, code: null };
}

/** Runs started from the workbench publish no activity events; their own record fills the feed. */
export function withRuns(items: FeedItem[], runs: RuntimeRun[]): FeedItem[] {
  const merged = new Map(items.map((item) => [item.id, item]));
  for (const run of runs) {
    const started = run.events?.find((event) => event.type === "tool_started");
    if (!started) continue; // Still waiting for approval, or denied: nothing ran.
    const ended = run.status === "running" ? null : run.events[run.events.length - 1];
    const outcome = ended ? runOutcome(run) : null;
    merged.set(run.run_id, {
      id: run.run_id,
      tool: String((started.payload as { tool?: string } | null)?.tool ?? run.message),
      status: !outcome ? "running" : outcome.ok ? "ok" : "failed",
      startedAt: Date.parse(started.timestamp) / 1000,
      endedAt: ended ? Date.parse(ended.timestamp) / 1000 : null,
      message: outcome?.message ?? null,
      code: outcome?.code ?? null,
      remediation: null,
      codePreview: null,
    });
  }
  const at = (item: FeedItem) => item.startedAt ?? item.endedAt ?? 0;
  return [...merged.values()].sort((a, b) => at(a) - at(b));
}

const TITLES: Record<string, string> = {
  "cad.execute_build123d": "Build geometry",
  "cad.edit_parameter": "Change a dimension",
  "cad.replace_part": "Replace a part",
  "cad.remove_part": "Remove a part",
  "cad.restore_snapshot": "Restore a snapshot",
  "cad.confirm_modeling_plan": "Confirm the modeling plan",
  "cae.setup_static": "Set loads and supports",
  "cae.apply_setup_patch": "Edit the analysis setup",
  "cae.generate_mesh": "Mesh",
  "cae.generate_solver_input": "Write the solver deck",
  "cae.run_solver": "Solve",
  "cae.run_simulation_pipeline": "Mesh and solve",
  "cae.mesh_convergence": "Mesh convergence study",
  "cae.extract_solver_results": "Read the results",
  "cae.extract_field_regions": "Find hot spots",
  "cae.compare_runs": "Compare runs",
  "opt.sizing_sweep": "Sizing sweep",
  "opt.doe_sizing_study": "Sizing study",
  "report.generate": "Write the report",
  "cad.generate_drawing": "Make the drawing",
};

export function toolTitle(tool: string): string {
  return TITLES[tool] ?? tool.replace(/^\w+\./, "").replace(/_/g, " ");
}
