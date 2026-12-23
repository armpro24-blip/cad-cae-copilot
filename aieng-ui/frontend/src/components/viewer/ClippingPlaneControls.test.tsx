/**
 * @vitest-environment happy-dom
 */
import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

import { ClippingPlaneControls } from "./ClippingPlaneControls";

afterEach(cleanup);

function renderControls(props: Partial<React.ComponentProps<typeof ClippingPlaneControls>> = {}) {
  const defaults = {
    axis: "x" as const,
    onAxisChange: vi.fn(),
    position: 0.5,
    onPositionChange: vi.fn(),
    flip: false,
    onFlipChange: vi.fn(),
  };
  return render(<ClippingPlaneControls {...defaults} {...props} />);
}

describe("ClippingPlaneControls", () => {
  it("switches axis with axis buttons", () => {
    const onAxisChange = vi.fn();
    renderControls({ axis: "x", onAxisChange });

    fireEvent.click(screen.getByLabelText("Set clip axis to y"));
    expect(onAxisChange).toHaveBeenCalledWith("y");
  });

  it("updates position via slider", () => {
    const onPositionChange = vi.fn();
    renderControls({ position: 0.2, onPositionChange });

    const slider = screen.getByRole("slider");
    fireEvent.change(slider, { target: { value: "0.75" } });
    expect(onPositionChange).toHaveBeenCalledWith(0.75);
  });

  it("flips side when flip button is clicked", () => {
    const onFlipChange = vi.fn();
    renderControls({ flip: false, onFlipChange });

    fireEvent.click(screen.getByRole("button", { name: "Flip side" }));
    expect(onFlipChange).toHaveBeenCalledWith(true);
  });
});
