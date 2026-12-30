/**
 * @vitest-environment happy-dom
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { EditableParametersPanel } from "./EditableParametersPanel";
import { openPanel } from "../test/openPanel";
import type { EditableParameter } from "../types";

afterEach(cleanup);

function param(overrides: Partial<EditableParameter> = {}): EditableParameter {
  return {
    feature_id: "f1",
    feature_name: "base_plate",
    feature_type: "named_part",
    scope: "local",
    parameter_name: "wall_thickness",
    cad_parameter_name: "WALL_THICKNESS",
    current_value: 3,
    min_value: 1,
    max_value: 10,
    ...overrides,
  };
}

describe("EditableParametersPanel inline edit (#223)", () => {
  it("renders nothing without parameters", () => {
    const { container } = render(<EditableParametersPanel parameters={[]} onPreview={vi.fn()} />);
    expect(container.firstChild).toBeNull();
  });

  it("shows an honest, non-blocking warning for an out-of-range value", () => {
    const onPreview = vi.fn();
    render(<EditableParametersPanel parameters={[param({ min_value: 1, max_value: 10 })]} onPreview={onPreview} />);
    openPanel(/Edit dimensions/i);
    const input = screen.getByLabelText("New value for Wall thickness") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "99" } });
    expect(screen.getByText(/above the allowed maximum 10/)).toBeTruthy();
    // non-blocking: the proposal still opens; the backend checks the limits
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(onPreview).toHaveBeenCalledWith(expect.objectContaining({ parameter_name: "wall_thickness" }), 99);
  });

  it("flags a global-scope parameter as rippling", () => {
    render(<EditableParametersPanel parameters={[param({ scope: "global" })]} onPreview={vi.fn()} />);
    openPanel(/Edit dimensions/i);
    fireEvent.change(screen.getByLabelText("New value for Wall thickness"), { target: { value: "5" } });
    expect(screen.getByText(/changes several parts/)).toBeTruthy();
  });

  it("offers the review only for a changed value and shows it below that dimension", () => {
    const outdated = vi.fn();
    const rib = param({ feature_id: "f2", feature_name: "rib", cad_parameter_name: "RIB_THICKNESS" });
    const panel = (review: { param: EditableParameter; card: string } | null) => (
      <EditableParametersPanel parameters={[param(), rib]} onPreview={vi.fn()} review={review} onReviewOutdated={outdated} />
    );
    const view = render(panel(null));
    openPanel(/Edit dimensions/i);
    expect(screen.queryByRole("button", { name: "Review" })).toBeNull();
    const input = screen.getByLabelText("New value for Rib thickness");
    fireEvent.change(input, { target: { value: "5" } });
    expect(screen.getAllByRole("button", { name: "Review" })).toHaveLength(1);

    view.rerender(panel({ param: rib, card: "What it affects" }));
    expect(screen.getByText("What it affects").closest(".ep-row")).toBe(input.closest(".ep-row"));
    expect(screen.queryByRole("button", { name: "Review" })).toBeNull();
    fireEvent.change(input, { target: { value: "6" } });
    expect(outdated).toHaveBeenCalled();
  });

  it("Review invokes onPreview with the parameter and entered value", () => {
    const onPreview = vi.fn();
    render(<EditableParametersPanel parameters={[param()]} onPreview={onPreview} />);
    openPanel(/Edit dimensions/i);
    const input = screen.getByLabelText("New value for Wall thickness") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "7" } });
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(onPreview).toHaveBeenCalledWith(expect.objectContaining({ parameter_name: "wall_thickness" }), 7);
  });
});
