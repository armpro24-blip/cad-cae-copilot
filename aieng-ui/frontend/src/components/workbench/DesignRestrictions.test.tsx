// @vitest-environment happy-dom
import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { DesignRestrictions } from "./DesignRestrictions";

test("shows only declared restrictions and uses unambiguous graph positions", () => {
  const rule = {
    source: "ai/protected_regions.json", feature_id: "b1", reason: "Keep wall thickness.",
    forbidden_operations: ["move", "resize"], allowed_operations: [],
  };
  const graphOnly = { type: "protect_feature", target: { id: "b1" }, reason: "Graph constraint" };
  const feature = { id: "b1", name: "Socket", parameters: { center_xy_mm: [-3, 5] } };
  const view = render(<DesignRestrictions expanded regions={[graphOnly, rule]} features={[feature]} />);
  expect(view.getByText("Socket (b1) · XY (-3, 5) mm")).toBeTruthy();
  expect(view.getByText("Prohibited: move, resize")).toBeTruthy();
  expect(view.getByText(rule.reason)).toBeTruthy();
  expect(view.queryByText(graphOnly.reason)).toBeNull();
  view.rerender(<DesignRestrictions expanded regions={[rule]} features={[feature, feature]} />);
  expect(view.getByText("b1")).toBeTruthy();
  view.rerender(<DesignRestrictions expanded regions={[graphOnly]} features={[feature]} />);
  expect(view.container.textContent).toBe("");
});
