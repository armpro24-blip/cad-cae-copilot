import type { Comparison, ComparisonChange } from "../api";
import { CAD, isNativePart } from "./conversion";

export const COMPARE_ACCEPT = [".step", ".stp", ...CAD].join(",");

export const comparable = (name: string) => [".step", ".stp"].some((end) => name.toLowerCase().endsWith(end)) || isNativePart(name);

const number = (value: number) => value.toLocaleString("en", { maximumSignificantDigits: 5 });
const size = (values: number[], digits = 5) =>
  values.map((value) => value.toLocaleString("en", { maximumSignificantDigits: digits })).join(" × ");

/** One change in the words that a drawing would use. */
export function sentence({ kind, values }: Pick<ComparisonChange, "kind" | "values">): string {
  const [a, b, c] = values.map(number);
  switch (kind) {
    case "hole_size": return `Hole Ø ${a} → ${b} mm`;
    case "hole_length": return `Hole Ø ${a}: depth ${b} → ${c} mm`;
    case "hole_moved": return `Hole Ø ${a} moved by ${b} mm`;
    case "hole_added": return `New hole Ø ${a} mm`;
    case "hole_removed": return `Hole Ø ${a} mm removed`;
    case "pin_size": return `Cylinder Ø ${a} → ${b} mm`;
    case "pin_length": return `Cylinder Ø ${a}: length ${b} → ${c} mm`;
    case "pin_moved": return `Cylinder Ø ${a} moved by ${b} mm`;
    case "pin_added": return `New cylinder Ø ${a} mm`;
    case "pin_removed": return `Cylinder Ø ${a} mm removed`;
    case "rounding_size": return `Rounding R ${a} → ${b} mm`;
    case "face_out": return `Flat face ${a} mm further out`;
    case "face_in": return `Flat face ${a} mm further in`;
    case "solid_moved": return `Solid moved by ${a} mm`;
    case "solid_added": return `New solid, ${size(values, 3)} mm`;
    case "solid_removed": return `Solid removed, ${size(values, 3)} mm`;
    default: return `Area reshaped, ${size(values, 3)} mm`;
  }
}

/** Overall figures, only where they differ. */
export function overall({ old, new: next }: Comparison): string[] {
  if (!old || !next) return [];
  const lines = [];
  if (size(old.size_mm) !== size(next.size_mm)) lines.push(`Size ${size(old.size_mm)} → ${size(next.size_mm)} mm`);
  const share = (next.volume_mm3 / old.volume_mm3 - 1) * 100;
  if (Math.abs(share) >= 0.005) lines.push(`Volume ${share > 0 ? "+" : "−"}${Math.abs(share).toLocaleString("en", { maximumSignificantDigits: 2 })} %`);
  if (old.solids !== next.solids) lines.push(`Solids ${old.solids} → ${next.solids}`);
  return lines;
}

/** What makes the list less certain. */
export function cautions({ kept = 1, scale, unexplained }: Comparison): string[] {
  if (scale) return [`The new part is ${number(scale)} times as large in every direction. Check for inches and millimetres.`];
  if (unexplained) return ["The volumes differ, but no changed surface was found. Compare the two files in your CAD program."];
  return kept < 0.05 ? ["The two files have almost no surface in common. Check that they show the same part."] : [];
}

/** The older file first, so that two files dropped together are in the likely order. */
export const byAge = (files: File[]) =>
  [...files].sort((a, b) => a.lastModified - b.lastModified || a.name.localeCompare(b.name, "en", { numeric: true }));

export function asText(result: Comparison, names: string[]): string {
  const changes = (result.changes ?? []).map((change) => `- ${change.count > 1 ? `${change.count} × ` : ""}${sentence(change)}`);
  if (!changes.length && !result.unexplained) changes.push("No difference in shape");
  return [`${names[0]} → ${names[1]}`, "", ...cautions(result), ...overall(result), ...changes].join("\n");
}
