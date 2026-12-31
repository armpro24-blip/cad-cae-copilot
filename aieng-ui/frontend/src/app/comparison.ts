import type { Comparison } from "../api";
import { CAD, isNativePart } from "./conversion";

export const COMPARE_ACCEPT = [".step", ".stp", ...CAD].join(",");

export const comparable = (name: string) => [".step", ".stp"].some((end) => name.toLowerCase().endsWith(end)) || isNativePart(name);

/** The older file first, so that two files dropped together are in the likely order. */
export const byAge = (files: File[]) =>
  [...files].sort((a, b) => a.lastModified - b.lastModified || a.name.localeCompare(b.name, "en", { numeric: true }));

export function asText(result: Comparison, names: string[]): string {
  const changes = (result.changes ?? []).map((change) => `- ${change.count > 1 ? `${change.count} × ` : ""}${change.text}`);
  if (!changes.length && !result.unexplained) changes.push("No difference in shape");
  return [`${names[0]} → ${names[1]}`, "", ...(result.cautions ?? []), ...(result.overall ?? []), ...changes].join("\n");
}
