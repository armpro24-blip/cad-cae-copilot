/**
 * @vitest-environment happy-dom
 */
import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

import { OptimizationPanel } from "./OptimizationPanel";
import { openPanel } from "../test/openPanel";
import type { OptimizationConvergence } from "../app/optimizationConvergence";
import type { OptimizationStudy } from "../app/optimizationStudy";

afterEach(cleanup);

function makeStudy(overrides: Partial<OptimizationStudy> = {}): OptimizationStudy {
  return {
    has_study: true,
    candidates: [],
    recommendation: null,
    report: null,
    safe_to_accept: false,
    baseline_modified: null,
    warnings: [],
    ...overrides,
  };
}

function makeConvergence(
  iterations: Array<{ index: number; objective: number | null; feasible: boolean }>,
): OptimizationConvergence {
  return {
    has_data: iterations.length > 0,
    iterations: iterations.map((it) => ({
      index: it.index,
      incumbent_candidate_id: `c${it.index}`,
      incumbent_objective: it.objective,
      feasible: it.feasible,
      evaluations_total: it.index * 4,
      failures_this_round: 0,
      convergence_verdict: "continue",
      safe_to_accept: false,
    })),
    latest_verdict: {
      converged: false,
      verdict: "continue",
      reason_codes: [],
      iteration_count: iterations.length,
    },
    config_used: { max_iterations: 20 },
  };
}

describe("OptimizationPanel", () => {
  const metrics = { max_displacement: 0.3, max_von_mises_stress: 90 };
  const baseline = { outcome: "baseline", verified: true,
    setup: { loads: [{ value_n: 500, direction: [0, 0, -1], target_feature: "pad" }] }, value: 5, mass_kg: 2, solve_count: 3, reason: "verified", metrics };
  const comparison = {
    status: "current", reason: "Manual review required", review_file: "edit_review_test.json",
    feature_id: "rib", parameter_name: "width", unit: "mm", case_name: null,
    solve_count: 7, solve_budget: 12, limits: { max_displacement: 1, max_von_mises_stress: 100 },
    baseline, proposals: [
      { ...baseline, outcome: "retained", value: 4, mass_kg: 1.8, saved_kg: 0.2, saved_percent: 10,
        metrics: { ...metrics, max_displacement: 0.33, max_von_mises_stress: 95 },
        bounded_margins: { max_von_mises_stress: 4.05 },
        convergence: { metrics: { max_von_mises_stress: { gci_fine_percent: 1 } } },
        levels: [{ size: 2, element_count: 1500, element_order: 2, metrics }] },
      { outcome: "rejected", reason: "limit exceeded", margins: { max_displacement: -0.5 }, solve_count: 1 },
      { outcome: "inconclusive", reason: "missing grids", solve_count: 0 },
    ],
  };

  it("compares edits without ranking artifacts or promotion controls and discloses indexed grids", () => {
    render(<OptimizationPanel study={null} editComparison={comparison} onRunCandidates={vi.fn()} />);
    openPanel(/Optimization study/);
    const region = screen.getByRole("region", { name: "Edit comparison" });
    for (const text of ["rib · width", "Governing case: unknown", "pad: 500 N [0, 0, -1]", "Displacement change: +10%", "7 / 12", "Retained for review only",
      "5 mm", "4 mm", "0.2 kg (10%)", "Limit 1 mm", "Limit 100 MPa", "90 MPa", "95 MPa", "4.05 MPa bounded",
      "1%", "Rejected", "limit exceeded", "-0.5 mm raw", "Inconclusive", "missing grids"]) {
      expect(region.textContent).toContain(text);
    }
    expect(screen.queryByRole("button", { name: /Accept|Run candidates/ })).toBeNull();
    const summary = screen.getByText("Exact evidence · proposals[0]");
    fireEvent.click(summary);
    const details = summary.closest("details");
    expect(details?.open).toBe(true);
    expect(details?.textContent).toContain("edit_review_test.json → edit_review.proposals[0]");
    expect(details?.textContent).toContain("levels[0] · 2 mm · 1500 elements");
    expect(details?.textContent).toContain('"element_order": 2');
  });

  it("never presents past or incomplete evidence as a current recommendation", () => {
    const view = render(<OptimizationPanel study={null} editComparison={{ ...comparison, status: "historical",
      proposals: [{ ...comparison.proposals[0], outcome: "previously_retained" }], reason: "Changed package" }} />);
    openPanel(/Optimization study/);
    expect(screen.getByText(/Historical — not a current recommendation/)).toBeTruthy();
    expect(screen.getByText(/Previously retained/)).toBeTruthy();
    expect(screen.queryByText(/Retained for review only/)).toBeNull();
    view.rerender(<OptimizationPanel study={null} editComparison={{ status: "incomplete", reason: "Unreadable audit" }} />);
    expect(screen.getByText(/Insufficient evidence/)).toBeTruthy();
    expect(screen.getByText("Unreadable audit")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("returns null when study is not meaningful", () => {
    const { container } = render(<OptimizationPanel study={makeStudy({ has_study: false })} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders candidate groups and accept button", () => {
    const study = makeStudy({
      candidates: [
        { candidate_id: "c1", rank: 1, feasibility: "feasible", score: 0.9, confidence: "high" },
      ],
      safe_to_accept: true,
    });
    render(<OptimizationPanel study={study} onUseInChat={vi.fn()} />);
    expect(screen.getByText("Optimization study")).toBeTruthy();
    openPanel(/Optimization study/i);
    expect(screen.getByText("#1")).toBeTruthy();
    expect(screen.getByText("c1")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Accept/i })).toBeTruthy();
  });

  it("renders study overview with objective, constraints, and ranking summary", () => {
    const study = makeStudy({
      candidates: [
        { candidate_id: "c1", rank: 1, feasibility: "feasible" },
      ],
      problem: {
        objective: { metric: "mass", sense: "minimize" },
        constraints: [{ type: "max_stress" }],
        variable_count: 3,
      },
      ranking: { best_candidate_id: "c1", next_action: "accept_candidate" },
      acceptance: { status: "pending" },
      report: {
        feasibility_summary: { feasible: 1, infeasible: 0 },
      },
    });
    const { container } = render(<OptimizationPanel study={study} />);
    openPanel(/Optimization study/i);
    expect(screen.getByText("Study overview")).toBeTruthy();
    expect(screen.getByText("Objective")).toBeTruthy();
    expect(screen.getByText("mass")).toBeTruthy();
    expect(screen.getByText("Variables")).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
    expect(screen.getByText("Constraints")).toBeTruthy();
    // "1" appears in multiple places; scope to the overview grid
    expect(container.querySelector(".optimization-overview-grid")?.textContent).toContain("1");
    expect(screen.getByText("Best candidate")).toBeTruthy();
    expect(screen.getByText("Next action")).toBeTruthy();
    expect(screen.getByText("accept_candidate")).toBeTruthy();
    expect(screen.getByText("Acceptance")).toBeTruthy();
    expect(screen.getByText("pending")).toBeTruthy();
    expect(screen.getByText("feasible: 1")).toBeTruthy();
  });

  it("expands candidate details on toggle click", () => {
    const study = makeStudy({
      candidates: [
        {
          candidate_id: "c1",
          rank: 1,
          feasibility: "infeasible",
          constraint_violations: ["stress too high"],
          objective_delta: { metric: "mass", delta_percent: -10, delta_absolute: -0.12, unit: "kg" },
          reasons: ["violated"],
          metrics_missing: ["deflection"],
          execution_status: "completed",
        },
      ],
    });
    const { container } = render(<OptimizationPanel study={study} />);
    openPanel(/Optimization study/i);

    // Details hidden initially
    expect(screen.queryByText("Violations")).toBeNull();

    const toggle = screen.getByRole("button", { name: /Expand details/i });
    fireEvent.click(toggle);

    expect(screen.getByText("Violations")).toBeTruthy();
    expect(screen.getByText("stress too high")).toBeTruthy();
    expect(screen.getByText("Objective delta")).toBeTruthy();
    expect(screen.getByText(/mass:/)).toBeTruthy();
    // objective delta shows the absolute change WITH its unit (#224)
    expect(container.querySelector(".optimization-delta-absolute")?.textContent).toContain("-0.12 kg");
    expect(screen.getByText("Notes")).toBeTruthy();
    expect(screen.getByText("violated")).toBeTruthy();
    expect(screen.getByText("Missing metrics")).toBeTruthy();
    expect(screen.getByText("deflection")).toBeTruthy();
    expect(screen.getByText("Execution")).toBeTruthy();
    expect(screen.getByText("completed")).toBeTruthy();

    // Collapse
    fireEvent.click(toggle);
    expect(screen.queryByText("Violations")).toBeNull();
  });

  it("renders iteration history when present", () => {
    const study = makeStudy({
      candidates: [],
      report: {
        iteration_history: [
          { index: 0, incumbent_candidate_id: "c1", incumbent_objective: 1.2, feasible: true, evaluations_total: 3, convergence_verdict: "continue" },
        ],
      },
    });
    const { container } = render(<OptimizationPanel study={study} />);
    openPanel(/Optimization study/i);
    expect(screen.getByText("Iteration history")).toBeTruthy();
    expect(screen.getByText("#")).toBeTruthy();
    expect(screen.getByText("Incumbent")).toBeTruthy();
    // "Objective" also appears in the overview when present; here it's just the table header
    expect(container.querySelector(".optimization-iteration-table")?.textContent).toContain("Objective");
    expect(screen.getByText("Feasible")).toBeTruthy();
    expect(screen.getByText("Evals")).toBeTruthy();
    expect(screen.getByText("Verdict")).toBeTruthy();
    expect(screen.getByText("continue")).toBeTruthy();
    expect(screen.getByText("Yes")).toBeTruthy();
  });

  it("renders missing stages transparency", () => {
    const study = makeStudy({
      candidates: [],
      report: { missing_stages: ["acceptance", "recommendation"] },
    });
    render(<OptimizationPanel study={study} />);
    openPanel(/Optimization study/i);
    expect(screen.getByText("Missing stages")).toBeTruthy();
    expect(screen.getByText("acceptance")).toBeTruthy();
    expect(screen.getByText("recommendation")).toBeTruthy();
  });

  it("renders failed candidates from report", () => {
    const study = makeStudy({
      candidates: [],
      report: {
        failed_candidates: [
          { candidate_id: "c2", execution_status: "compile_failed", feasibility: "failed", reasons: ["build error"] },
        ],
      },
    });
    render(<OptimizationPanel study={study} />);
    openPanel(/Optimization study/i);
    expect(screen.getByText("Failed")).toBeTruthy();
    expect(screen.getByText("c2")).toBeTruthy();
    expect(screen.getByText("compile_failed")).toBeTruthy();
    expect(screen.getByText("build error")).toBeTruthy();
  });

  it("drafts accept command via onUseInChat", () => {
    const onUseInChat = vi.fn();
    const study = makeStudy({
      candidates: [{ candidate_id: "c1", rank: 1, feasibility: "feasible" }],
      safe_to_accept: true,
    });
    render(<OptimizationPanel study={study} onUseInChat={onUseInChat} />);
    openPanel(/Optimization study/i);
    // There is only one enabled Accept button in this single-feasible-candidate study
    const acceptBtn = screen.getAllByRole("button", { name: /Accept/i }).find((b) => !b.hasAttribute("disabled"));
    expect(acceptBtn).toBeTruthy();
    fireEvent.click(acceptBtn!);
    expect(onUseInChat).toHaveBeenCalledWith("/design-study accept candidate c1");
  });

  it("runs candidate patches through the explicit derived-workspace action", () => {
    const onRunCandidates = vi.fn();
    const study = makeStudy({
      candidates: [{ candidate_id: "c1", rank: 1, feasibility: "unknown" }],
    });
    render(<OptimizationPanel study={study} onRunCandidates={onRunCandidates} />);
    openPanel(/Optimization study/i);

    fireEvent.click(screen.getByRole("button", { name: /Run candidates/i }));
    expect(onRunCandidates).toHaveBeenCalledTimes(1);
  });

  it("disables the run-candidates action while busy", () => {
    const study = makeStudy({
      candidates: [{ candidate_id: "c1", rank: 1, feasibility: "unknown" }],
    });
    render(<OptimizationPanel study={study} onRunCandidates={vi.fn()} running />);
    openPanel(/Optimization study/i);

    expect(screen.getByRole("button", { name: /Running/i }).hasAttribute("disabled")).toBe(true);
  });

  it("renders the convergence chart when convergence data is provided", () => {
    const study = makeStudy({
      candidates: [{ candidate_id: "c1", rank: 1, feasibility: "feasible" }],
      safe_to_accept: true,
    });
    const convergence = makeConvergence([
      { index: 1, objective: 1.0, feasible: true },
      { index: 2, objective: 0.9, feasible: true },
    ]);

    render(<OptimizationPanel study={study} convergence={convergence} />);
    openPanel(/Optimization study/i);
    expect(screen.getByRole("img", { name: "Incumbent objective over iterations" })).toBeTruthy();
  });

  it("omits the convergence chart when convergence has no iterations", () => {
    const study = makeStudy({
      candidates: [{ candidate_id: "c1", rank: 1, feasibility: "feasible" }],
    });
    const convergence: OptimizationConvergence = {
      has_data: false,
      iterations: [],
      latest_verdict: null,
      config_used: null,
    };

    const { container } = render(<OptimizationPanel study={study} convergence={convergence} />);
    openPanel(/Optimization study/i);
    expect(container.querySelector('[role="img"]')).toBeNull();
  });
});
