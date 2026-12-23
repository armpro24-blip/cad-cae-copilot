import { expect, it } from "vitest";

import { resolveVerdicts } from "./verdicts";

type Result = Parameters<typeof resolveVerdicts>[0];
const result = (contract: object, targets?: object) => ({
  status: { has_results: true },
  result_contract: { claim_tier: "executed_solver_result", completed_solver_run_ids: ["run_001"], ...contract },
  design_target_comparisons: targets ? { summary: targets } : undefined,
}) as unknown as Result;
const read = (value: Result) => resolveVerdicts(value).map((verdict) => [verdict.value, verdict.tone]);

it("keeps solved, credible and acceptable apart", () => {
  expect(read(result({}))).toEqual([["Solved", "ok"], ["Solver result", "ok"], ["No targets set", "idle"]]);
  // A completed solve on a coarse mesh that meets its limits is still not trustworthy.
  expect(read(result({ claim_tier: "unreliable_mesh" }, { total: 2, pass: 2, fail: 0 })))
    .toEqual([["Solved", "ok"], ["Mesh too coarse", "bad"], ["2 of 2 pass", "ok"]]);
  expect(read(result({ claim_tier: "stale_geometry" }))[1]).toEqual(["Outdated: model changed", "bad"]);
});

it("does not carry a pass or a failure over to a changed model", () => {
  for (const targets of [{ total: 1, pass: 1, fail: 0 }, { total: 1, pass: 0, fail: 1 }]) {
    const acceptance = resolveVerdicts(result({ claim_tier: "stale_geometry" }, targets))[2];
    expect(acceptance).toMatchObject({ value: "Solve again to know", tone: "idle" });
    expect(acceptance.detail[0]).toContain(targets.pass ? "1 of 1 pass" : "1 of 1 fail");
  }
});

it("shows the backend's qualifications instead of an unqualified pass", () => {
  const [, credibility] = resolveVerdicts(result({ qualifications: ["Mesh study did not converge"] }));
  expect(credibility).toMatchObject({ value: "With reservations", tone: "warn" });
  expect(credibility.detail).toContain("Mesh study did not converge");
});

it("never reads missing evidence as a pass", () => {
  expect(read(null)).toEqual([["Not run", "idle"], ["Not evaluated", "idle"], ["No targets set", "idle"]]);
  expect(read(result({ completed_solver_run_ids: [] }))[0]).toEqual(["No run recorded", "warn"]);
  expect(read(result({}, { total: 3, pass: 2, fail: 0, unknown: 1 }))[2]).toEqual(["1 of 3 unknown", "warn"]);
  expect(read(result({}, { total: 3, pass: 1, fail: 1, unknown: 1 }))[2]).toEqual(["1 of 3 fail", "bad"]);
  expect(read(result({ claim_tier: "some_new_tier" }))[1]).toEqual(["some new tier", "warn"]);
});
