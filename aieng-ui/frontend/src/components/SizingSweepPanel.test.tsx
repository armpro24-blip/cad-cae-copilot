/**
 * @vitest-environment happy-dom
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { SizingSweepPanel } from "./SizingSweepPanel";
import { openPanel } from "../test/openPanel";
import type { SizingSweepReport } from "../types";

afterEach(() => { cleanup(); localStorage.clear(); });

const makeReport = (): SizingSweepReport => ({
  status: "ok",
  tool: "opt.sizing_sweep",
  project_id: "proj_1",
  feature_id: "feat_wall",
  parameter_name: "thickness",
  objective: "min_mass",
  objective_metric: "mass",
  swept_values: [2, 3],
  constraint: { stress_limit: 250, safety_factor: 1.5 },
  variants: [
    {
      value: 2.0,
      metrics: { mass: 1.0, max_von_mises_stress: 260 },
      solver_executed: true,
      status: "infeasible",
      rank: 2,
      objective_value: 1.0,
    },
    {
      value: 3.0,
      metrics: { mass: 1.5, max_von_mises_stress: 180 },
      solver_executed: true,
      status: "feasible",
      rank: 1,
      objective_value: 1.5,
    },
  ],
  variant_count: 2,
  feasible_count: 1,
  recommended: {
    value: 3.0,
    metrics: { mass: 1.5, max_von_mises_stress: 180 },
    solver_executed: true,
    status: "feasible",
    rank: 1,
    objective_value: 1.5,
  },
  recommendation_reason: "value=3.0 minimizes mass",
  safe_to_apply: true,
});

describe("SizingSweepPanel", () => {
  it("renders nothing without a meaningful report", () => {
    const { container } = render(<SizingSweepPanel report={null} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders the variant table and winner button", () => {
    const onUseInChat = vi.fn();
    render(<SizingSweepPanel report={makeReport()} onUseInChat={onUseInChat} />);
    expect(screen.getByText("Sizing sweep")).toBeTruthy();
    openPanel(/Sizing sweep/i);
    expect(screen.getByRole("button", { name: "Run again" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Apply winner" })).toBeTruthy();
    expect(screen.getAllByRole("row")).toHaveLength(3); // header + 2 variants
  });

  it("drafts a repeat sizing sweep with feature id, parameter, values, and constraints", () => {
    const onUseInChat = vi.fn();
    render(<SizingSweepPanel report={makeReport()} onUseInChat={onUseInChat} />);
    openPanel(/Sizing sweep/i);
    fireEvent.click(screen.getByRole("button", { name: "Run again" }));
    expect(onUseInChat).toHaveBeenCalledWith(
      "Run opt.sizing_sweep project_id=proj_1 featureId=feat_wall parameterName=thickness values=[2, 3] objective=min_mass stress_limit=250 safety_factor=1.5 apply_winner=false",
    );
  });

  it("says why a value that met the limits is not recommended", () => {
    const onUseInChat = vi.fn();
    render(<SizingSweepPanel onUseInChat={onUseInChat} report={{
      ...makeReport(), parameter_name: "thickness_mm", recommended: null, safe_to_apply: false,
      recommendation_reason: "Load sensitivity: no_margin. See load_margin.",
      load_margin: {
        status: "no_margin", screening_winner: 3, load_factor: 1.1, rotation_deg: 5,
        limits: { max_displacement: 0.58 }, metrics: { max_displacement: 0.611465 }, violations: ["max_displacement"],
      },
    }} />);
    expect(screen.getByText("Recommendation withdrawn")).toBeTruthy();
    openPanel(/Sizing sweep/i);
    expect(screen.getByText(/thickness 3 mm passes under the load you gave\. With 10% more load, tilted 5°, displacement reaches 0.611 mm, above the 0.58 mm limit/)).toBeTruthy();
    expect(screen.getByText("withdrawn")).toBeTruthy();
    expect(screen.queryByText("feasible")).toBeNull();
    expect(screen.queryByRole("button", { name: "Apply winner" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Run again" }));
    expect(onUseInChat).toHaveBeenCalledWith(expect.stringContaining("check_margin=true"));
  });

  it("says when the load check itself did not finish", () => {
    render(<SizingSweepPanel report={{
      ...makeReport(), recommended: null, safe_to_apply: false,
      recommendation_reason: "Load sensitivity: unknown. See load_margin.",
      load_margin: { status: "unknown", screening_winner: 3, reason: "budget_exhausted" },
    }} />);
    openPanel(/Sizing sweep/i);
    expect(screen.getByText("The check with a changed load could not be completed: budget exhausted.")).toBeTruthy();
  });

  it("gives the backend's reason when the finer mesh did not confirm the value", () => {
    render(<SizingSweepPanel report={{
      ...makeReport(), recommended: null, safe_to_apply: false,
      recommendation_reason: "Screening winner not verified: solver_error.",
      convergence: { screening_winner: 3, verified: false },
    }} />);
    openPanel(/Sizing sweep/i);
    expect(screen.getByText("Screening winner not verified: solver_error.")).toBeTruthy();
    expect(screen.getByText("withdrawn")).toBeTruthy();
  });

  it("drafts the winner on button click", () => {
    const onUseInChat = vi.fn();
    render(<SizingSweepPanel report={makeReport()} onUseInChat={onUseInChat} />);
    openPanel(/Sizing sweep/i);
    fireEvent.click(screen.getByRole("button", { name: "Apply winner" }));
    expect(onUseInChat).toHaveBeenCalledWith("Set thickness to 3");
  });
});
