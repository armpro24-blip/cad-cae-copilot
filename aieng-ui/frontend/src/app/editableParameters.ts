/** Pure shaping helpers for the "Edit dimensions" panel. No React, no I/O. */

import type { EditableParameter } from "../types";

export type ParameterScope = "local" | "global" | "unscoped";

export type ParameterGroup = {
  title: string;
  /** A part's own name is shown as written; other titles are translated. */
  isPart: boolean;
  parameters: EditableParameter[];
};

function normalizeScope(scope: string): ParameterScope {
  return scope === "global" || scope === "unscoped" ? scope : "local";
}

/** The dimensions of each part by name, then the shared ones, then those that match no part. */
export function groupParameters(parameters: EditableParameter[]): ParameterGroup[] {
  const inScope = (scope: ParameterScope) => parameters.filter((param) => normalizeScope(param.scope) === scope);
  const local = inScope("local");
  const parts = [...new Set(local.map((param) => param.feature_name || ""))].sort((a, b) => a.localeCompare(b));
  return [
    ...parts.map((title) => ({ title, isPart: true, parameters: local.filter((param) => (param.feature_name || "") === title) })),
    { title: "Shared by several parts", isPart: false, parameters: inScope("global") },
    { title: "Other dimensions", isPart: false, parameters: inScope("unscoped") },
  ].filter((group) => group.parameters.length > 0);
}

/** The name its author gave a dimension, e.g. PLATE_THICKNESS -> "Plate thickness". */
export function dimensionName(param: EditableParameter): string {
  const words = (param.cad_parameter_name || param.parameter_name).replace(/_(mm|deg)$/i, "").replace(/_/g, " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function dimensionUnit(param: EditableParameter): string {
  return /_(mm|deg)$/.exec(param.parameter_name)?.[1] ?? "";
}

/** Format a numeric value compactly (drops a trailing `.0`). Empty for null. */
export function formatNumber(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "";
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
}

/** "0.15 – 15" when both bounds are present, else "" . */
export function formatRange(min: number | null | undefined, max: number | null | undefined): string {
  const lo = formatNumber(min);
  const hi = formatNumber(max);
  if (!lo && !hi) return "";
  return `${lo || "?"} – ${hi || "?"}`;
}

/**
 * Honest, non-blocking warning for a proposed parameter value, or null. Surfaces
 * range + scope honesty in the UI before the user commits — but never blocks the
 * draft (the backend owns the actual range/scope enforcement and confirmation).
 */
export function parameterEditWarning(param: EditableParameter, value: number): string | null {
  if (!Number.isFinite(value)) return "Enter a numeric value.";
  const warns: string[] = [];
  if (typeof param.min_value === "number" && value < param.min_value) {
    warns.push(`below the allowed minimum ${formatNumber(param.min_value)}`);
  }
  if (typeof param.max_value === "number" && value > param.max_value) {
    warns.push(`above the allowed maximum ${formatNumber(param.max_value)}`);
  }
  if (normalizeScope(param.scope) === "global") {
    warns.push("shared: this changes several parts");
  }
  return warns.length ? warns.join("; ") : null;
}
