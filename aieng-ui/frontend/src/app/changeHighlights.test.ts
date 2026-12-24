import { expect, it } from "vitest";

import type { ChangeFact, ChangeRecord } from "../types";
import { diameterFocus } from "./changeHighlights";

const wall = { surface_type: "cylinder", radius_mm: 4, body_id: "base" };
const graph = {
  groups: {}, featureFaces: {},
  faces: {
    a: { id: "a", ...wall },
    b: { id: "b", ...wall },
    plane: { id: "plane", surface_type: "plane", body_id: "base" },
    other: { id: "other", surface_type: "plane", body_id: "tab" },
  },
};
const bore: ChangeFact = { kind: "diameter", before: 6, after: 8, unit: "mm", count: 1, face_ids: ["a"] };
const edit: ChangeRecord = { certainty: "partial", facts: [bore], changed_face_ids: ["plane", "a"] };

it("focuses the named bore, not another cylinder with the same radius", () => {
  expect(diameterFocus(edit, graph)).toEqual(["a"]);
  expect(edit.changed_face_ids).toEqual(["plane", "a"]);
});

it("includes every changed wall in a pattern or separate diameter facts", () => {
  const both = { ...edit, changed_face_ids: ["plane", "a", "b"] };
  expect(diameterFocus({ ...both, facts: [{ ...bore, count: 2, face_ids: ["a", "b"] }] }, graph)).toEqual(["a", "b"]);
  expect(diameterFocus({ ...both, facts: [bore, { ...bore, before: 7, face_ids: ["b"] }] }, graph)).toEqual(["a", "b"]);
});

it.each<ChangeRecord>([
  { facts: [{ ...bore, count: 2 }] },
  { facts: [{ ...bore, after: 10 }] },
  { facts: [{ ...bore, face_ids: ["b"] }] },
  { facts: [bore, bore] },
  { facts: [bore, { kind: "size", face_ids: ["plane"] }] },
  { changed_face_ids: ["a", "b", "plane"] },
  { changed_face_ids: ["a", "other"] },
  { unexpected_parts: ["tab"] },
  { certainty: "unknown" },
])("retains full highlighting for ambiguous or independent changes: %j", (overrides) => {
  expect(diameterFocus({ ...edit, ...overrides }, graph)).toBeNull();
});
