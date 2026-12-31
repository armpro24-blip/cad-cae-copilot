/**
 * @vitest-environment happy-dom
 */
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import { CritiquePanel } from "./CritiquePanel";
import { openPanel } from "../test/openPanel";
import type { CritiqueFinding, StandardFastenerPlanSummary } from "../types";

afterEach(cleanup);

function finding(overrides: Partial<CritiqueFinding> = {}): CritiqueFinding {
  return {
    severity: "medium",
    rule: "min_wall_thickness",
    observation: "wall is thin",
    suggested_fix: "increase wall thickness",
    ...overrides,
  };
}

function fastenerPlan(overrides: Partial<StandardFastenerPlanSummary> = {}): StandardFastenerPlanSummary {
  return {
    status: "ok",
    advisory_only: true,
    mutates_geometry: false,
    matched_count: 2,
    plan_count: 2,
    ...overrides,
  };
}

describe("CritiquePanel manufacturing hints", () => {
  it("renders nothing without findings or standard fastener matches", () => {
    const { container } = render(<CritiquePanel findings={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("surfaces advisory fastener plans without mutating geometry", () => {
    render(<CritiquePanel findings={[]} standardFastenerPlan={fastenerPlan()} />);
    openPanel(/Engineering critique/i);
    expect(screen.getByText("Standard fasteners")).toBeTruthy();
    expect(screen.getByText("2 matched holes; 2 advisory fastener plans")).toBeTruthy();
  });

  it("reads the suggested fix out with its finding", () => {
    render(<CritiquePanel findings={[finding()]} />);
    openPanel(/Engineering critique/i);
    expect(screen.getByText("increase wall thickness")).toBeTruthy();
  });
});
