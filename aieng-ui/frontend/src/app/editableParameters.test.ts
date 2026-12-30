import { expect, test } from "vitest";

import type { EditableParameter } from "../types";
import {
  dimensionName,
  dimensionUnit,
  formatNumber,
  formatRange,
  groupParameters,
  parameterEditWarning,
} from "./editableParameters";

function param(overrides: Partial<EditableParameter>): EditableParameter {
  return {
    feature_id: "f",
    feature_name: "feat",
    feature_type: "named_part",
    scope: "local",
    parameter_name: "thickness_mm",
    cad_parameter_name: "WALL_THICKNESS",
    current_value: 3,
    min_value: 0.15,
    max_value: 15,
    ...overrides,
  };
}

test("groupParameters lists each part, then shared dimensions, then the rest", () => {
  const groups = groupParameters([
    param({ scope: "unscoped", feature_name: "Model Parameters" }),
    param({ scope: "global", feature_name: "Global Parameters" }),
    param({ scope: "local", feature_name: "motor_pod" }),
    param({ scope: "weird", feature_name: "leg" }),
    param({ scope: "local", feature_name: "motor_pod", cad_parameter_name: "POD_HEIGHT" }),
  ]);
  expect(groups.map((group) => [group.title, group.parameters.length])).toEqual([
    ["leg", 1], ["motor_pod", 2], ["Shared by several parts", 1], ["Other dimensions", 1],
  ]);
});

test("a dimension goes by its author's name and shows its unit", () => {
  expect(dimensionName(param({}))).toBe("Wall thickness");
  expect(dimensionName(param({ cad_parameter_name: "", parameter_name: "tilt_deg" }))).toBe("Tilt");
  expect([param({}), param({ parameter_name: "tilt_deg" }), param({ parameter_name: "count" })].map(dimensionUnit))
    .toEqual(["mm", "deg", ""]);
});

test("formatNumber trims trailing .0 and handles null", () => {
  expect(formatNumber(5)).toBe("5");
  expect(formatNumber(4.5)).toBe("4.5");
  expect(formatNumber(null)).toBe("");
  expect(formatNumber(undefined)).toBe("");
});

test("formatRange renders both bounds or empty", () => {
  expect(formatRange(0.15, 15)).toBe("0.15 – 15");
  expect(formatRange(null, null)).toBe("");
  expect(formatRange(2, null)).toBe("2 – ?");
});

test("parameterEditWarning is null for an in-range local value", () => {
  expect(parameterEditWarning(param({ scope: "local" }), 5)).toBeNull();
});

test("parameterEditWarning flags out-of-range values (honesty, non-blocking)", () => {
  expect(parameterEditWarning(param({ min_value: 1, max_value: 10 }), 0.5)).toContain(
    "below the allowed minimum 1",
  );
  expect(parameterEditWarning(param({ min_value: 1, max_value: 10 }), 99)).toContain(
    "above the allowed maximum 10",
  );
  expect(parameterEditWarning(param({}), NaN)).toBe("Enter a numeric value.");
});

test("parameterEditWarning flags global scope as rippling", () => {
  expect(parameterEditWarning(param({ scope: "global" }), 5)).toContain("changes several parts");
});
