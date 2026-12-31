// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { SolverFieldDescriptor } from "../types";
import { FieldLegend } from "./FieldLegend";

const field = {
  field_name: "von_mises", source: "frd", unit: "MPa", min_value: 0, max_value: 10, values: [0, 10], colormap: "thermal",
} as unknown as SolverFieldDescriptor;

afterEach(cleanup);

it("offers a new solve next to the warning about old results", () => {
  const solve = vi.fn();
  render(<FieldLegend descriptor={field} warning="Solved before the last model change." onSolveAgain={solve} />);
  fireEvent.click(screen.getByRole("button", { name: "Solve again…" }));
  expect(solve).toHaveBeenCalledOnce();
});

it("only warns where no solve can be asked for", () => {
  render(<FieldLegend descriptor={field} warning="Solved before the last model change." />);
  expect(screen.getByText("Solved before the last model change.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Solve again…" })).toBeNull();
});
