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

const passing = { total: 2, pass: 2, fail: 0, unknown: 0, not_evaluated: 0 };
const nodal = {
  target_id: "displacement", status: "pass", actual: { value: 0.157178, unit: "mm" },
  expected: { comparator: "<=", threshold: 0.2 },
  evidence: { run_id: "sizing_solve", component: "Uz", governing_face_ids: ["face_004", "face_006"] },
};
const mass = {
  target_id: "mass", metric: "total_mass", status: "pass", actual: { value: 0.130248, unit: "kg" },
  expected: { comparator: "<=", threshold: 0.15 }, evidence: { run_id: "sizing_solve" },
};
const current = (comparison: object | null, contract = {}) =>
  resolveVerdicts({ ...result(contract, passing), current_target_comparison: comparison } as Result)[2];

it("reports current limits, governing ties and run rather than the archived pass", () => {
  const verdict = current({
    summary: { ...passing, pass: 1, fail: 1 },
    items: [{ ...nodal, status: "fail", expected: { comparator: "<=", threshold: 0.1 } }, mass],
  });
  expect(verdict).toMatchObject({ value: "1 of 2 fail", tone: "bad" });
  expect(verdict.detail.join(" ")).toMatch(/Current.*Uz.*0.157178 mm.*0.1 mm.*tie.*face_004.*face_006.*sizing_solve.*0.130248 kg.*0.15 kg/);
  expect(resolveVerdicts(result({}, passing))[2].detail).toContain("Archived checks");
});

it("holds acceptance with the backend load conflict note once", () => {
  const notes = "face_004: draft 80 N, deck 60 N";
  const items = [nodal, mass].map(item => ({ ...item, status: "unknown", reason_code: "load_intent_conflict", notes }));
  const verdict = current({ summary: { ...passing, pass: 0, unknown: 2 }, items });
  expect(verdict).toMatchObject({ value: "On hold: load conflict", tone: "warn" });
  expect(verdict.detail.filter(line => line === notes)).toHaveLength(1);
});

it("requires complete consistent evidence and a fresh model to pass", () => {
  const items = [nodal, mass];
  const comparison = { summary: passing, items };
  expect(current(comparison).tone).toBe("ok");
  const stale = resolveVerdicts({
    ...result({}, passing), current_target_comparison: comparison,
    revalidation_status: { requires_revalidation: true },
  } as Result)[2];
  expect(stale.value).toBe("Solve again to know");
  expect(stale.detail.join(" ")).not.toContain("pass");
  expect(current(comparison, { claim_tier: "stale_geometry" }).value).toBe("Solve again to know");
  expect(current(null, { claim_tier: "stale_geometry" }).value).toBe("Solve again to know");
  expect(current(null).value).toBe("Not evaluated");
  expect(current({ summary: passing, items: [mass] }).tone).not.toBe("ok");
  expect(current({ summary: passing, items: [mass, { ...nodal, status: "unknown" }] }).tone).not.toBe("ok");
  for (const pass of [undefined, 1, -1, 2.5]) {
    const summary = { ...passing, pass };
    expect(current({ summary, items }).tone).not.toBe("ok");
    expect(read(result({}, summary))[2][1]).not.toBe("ok");
  }
});
