/**
 * @vitest-environment happy-dom
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { MeshConvergencePanel } from "./MeshConvergencePanel";
import { openPanel } from "../test/openPanel";
import type { MeshConvergenceReport } from "../types";

afterEach(cleanup);

const makeReport = (overall: string = "converged"): MeshConvergenceReport => ({
  status: "ok",
  tool: "cae.mesh_convergence",
  mesh_sizes: [1.0, 0.5, 0.25],
  solved_count: 3,
  convergence: {
    max_von_mises_stress: {
      metric: "max_von_mises_stress",
      level_count: 3,
      gci_fine_percent: 0.8,
      converged: overall === "converged",
      verdict: overall === "converged" ? "converged" : "not_converged",
    },
  },
  verdicts: { max_von_mises_stress: overall === "converged" ? "converged" : "not_converged" },
  overall_verdict: overall,
});

describe("MeshConvergencePanel", () => {
  it("renders nothing without a meaningful report", () => {
    const { container } = render(<MeshConvergencePanel report={null} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders the metric table when converged", () => {
    render(<MeshConvergencePanel report={makeReport("converged")} />);
    expect(screen.getByText("Mesh convergence")).toBeTruthy();
    openPanel(/Mesh convergence/i);
    expect(screen.getByText("max_von_mises_stress")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Finer mesh" })).toBeNull();
  });

  it("offers a finer-mesh draft when not converged", () => {
    const onUseInChat = vi.fn();
    render(<MeshConvergencePanel report={makeReport("not_converged")} onUseInChat={onUseInChat} />);
    openPanel(/Mesh convergence/i);
    fireEvent.click(screen.getByRole("button", { name: "Finer mesh" }));
    expect(onUseInChat).toHaveBeenCalledWith("Solve again with a 0.125 mm mesh and report whether the results converge");
  });

  it.each(["not_converged", "indeterminate"])("shows automatic order guidance for %s", (verdict) => {
    const report: MeshConvergenceReport = {
      ...makeReport(verdict),
      auto_order: true,
      initial_order: { element_order: 1, reason: "Direct axial loading." },
      solves: [
        { size: 1, element_order: 1 },
        { size: 0.5, element_order: 1 },
        { size: 0.5, element_order: 2 },
      ],
      next_step: "Review the solver budget.",
    };
    render(<MeshConvergencePanel report={report} onUseInChat={vi.fn()} />);
    openPanel(/Mesh convergence/i);
    expect(screen.getByText("Element orders tried: 1 → 1 → 2")).toBeTruthy();
    expect(screen.getByText("Initial elements: linear. Direct axial loading.")).toBeTruthy();
    expect(screen.getByText("Apparent order")).toBeTruthy();
    expect(screen.getByText(report.next_step!)).toBeTruthy();
    expect(screen.queryByText(/finer mesh/i)).toBeNull();
  });

  it("separates candidate edits from protected regions", () => {
    const report: MeshConvergenceReport = {
      ...makeReport(),
      region_strength: { regions: {
        web: { action: "reduce_candidate" },
        flange: { action: "hold", reasons: ["Protected interface"] },
      } },
    };
    render(<MeshConvergencePanel report={report} />);
    openPanel(/Mesh convergence/i);
    expect(screen.getByText("web: Consider mass reduction")).toBeTruthy();
    expect(screen.getByText(/flange: Hold.*Protected interface/)).toBeTruthy();
  });

  it("shows a stress hold instead of recommending blind refinement", () => {
    const report: MeshConvergenceReport = {
      ...makeReport("not_converged"),
      stress_diagnosis: {
        classification: "suspected_singularity",
        reason: "Peak rises at the same sharp corner.",
        guidance: "Review the corner before adding material.",
        withhold_reinforcement: true,
      },
    };
    render(<MeshConvergencePanel report={report} onUseInChat={vi.fn()} />);
    openPanel(/Mesh convergence/i);
    expect(screen.getByText("Possible stress singularity")).toBeTruthy();
    expect(screen.getByText(report.stress_diagnosis!.guidance)).toBeTruthy();
    expect(screen.queryByText(/finer mesh/i)).toBeNull();
  });

  it("shows automatic guidance even without successful solves", () => {
    const report = { auto_order: true, solved_count: 0, overall_verdict: "no_solves", next_step: "Check setup." };
    render(<MeshConvergencePanel report={report} />);
    openPanel(/Mesh convergence/i);
    expect(screen.getByText(report.next_step)).toBeTruthy();
  });
});
