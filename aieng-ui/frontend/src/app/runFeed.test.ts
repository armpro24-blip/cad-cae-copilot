import { expect, it } from "vitest";

import type { AgentActivityEvent } from "../appUtils";
import type { RuntimeRun } from "../types";
import { applyFeedEvent, runOutcome, withRuns, type FeedItem } from "./runFeed";

const event = (type: string, extra: Partial<AgentActivityEvent> = {}) =>
  ({ type, tool: "cae.run_solver", call_id: "c1", ts: 10, ...extra }) as AgentActivityEvent;
const play = (...events: AgentActivityEvent[]) => events.reduce<FeedItem[]>((items, item) => applyFeedEvent(items, item), []);

it("turns a start and its end into one step with a duration", () => {
  expect(play(event("tool_started"))).toMatchObject([{ status: "running", startedAt: 10, endedAt: null }]);
  expect(play(event("tool_started"), event("tool_completed", { ts: 44, status: "ok" })))
    .toMatchObject([{ status: "ok", startedAt: 10, endedAt: 44 }]);
});

it("shows a refusal as failed with its reason, although the call itself completed", () => {
  const [item] = play(event("tool_started"), event("tool_completed", {
    status: "refused", code: "stale_mesh", message: "Mesh predates the edit", remediation: "Mesh again",
  }));
  expect(item).toMatchObject({ status: "failed", code: "stale_mesh", message: "Mesh predates the edit", remediation: "Mesh again" });
});

it("does not reopen a finished step when history replays its start", () => {
  expect(play(event("tool_started"), event("tool_failed", { ts: 12 }), event("tool_started")))
    .toMatchObject([{ status: "failed", endedAt: 12 }]);
});

it("ignores events that are not tool calls", () => {
  expect(play(event("project_changed"), { type: "tool_started" } as AgentActivityEvent)).toEqual([]);
});

it("believes the tool's own error over a run marked completed", () => {
  const run = (output: object, status = "completed") => ({
    status, summary: "Completed 1/1 tool call(s) successfully.", errors: [], tool_results: [{ status: "success", output }],
  }) as unknown as RuntimeRun;
  expect(runOutcome(run({ status: "error", ok: false, code: "solver_not_found", message: "CalculiX command unavailable" })))
    .toEqual({ ok: false, code: "solver_not_found", message: "CalculiX command unavailable" });
  expect(runOutcome(run({ status: "ok", run_id: "run_003", warnings: ["Face moved"] })))
    .toEqual({ ok: true, code: null, message: "Finished run_003. Face moved" });
  expect(runOutcome({ ...run({}, "failed"), tool_results: [], errors: ["crashed"] }))
    .toEqual({ ok: false, code: null, message: "crashed" });
});

it("shows a run from its stored record, and nothing for one that never started", () => {
  const at = (type: string, second: number) => ({ type, timestamp: `2026-01-01T00:00:0${second}Z`, payload: { tool: "cae.run_simulation_pipeline" } });
  const run = (run_id: string, status: string, events: object[]) => ({ run_id, status, events, tool_results: [], errors: [], summary: "" }) as unknown as RuntimeRun;
  const feed = withRuns([], [
    run("late", "running", [at("tool_started", 5)]),
    run("done", "completed", [at("tool_started", 1), at("run_completed", 4)]),
    run("asked", "awaiting_approval", [at("approval_required", 6)]),
  ]);
  expect(feed.map((item) => [item.id, item.status, item.endedAt === null ? null : item.endedAt - item.startedAt!]))
    .toEqual([["done", "ok", 3], ["late", "running", null]]);
});

it("marks a call that stopped with a question as neither done nor failed", () => {
  const [item] = applyFeedEvent([], { type: "tool_completed", tool: "cae.setup_static", status: "needs_user_input", message: "Which face?" } as never);
  expect([item.status, item.message]).toEqual(["question", "Which face?"]);
});
