import { describe, expect, it } from "vitest";

import type { ChangeRecord } from "../types";
import { changeSentence } from "./changeSentence";

const record = (overrides: Partial<ChangeRecord> = {}): ChangeRecord => ({
  from_revision_id: "r1", to_revision_id: "r2", certainty: "known",
  facts: [{ kind: "diameter", part: "base_plate", count: 4, before: 6, after: 8, unit: "mm", face_ids: [] }],
  ...overrides,
});

describe("changeSentence", () => {
  it("states a verified change in both languages", () => {
    expect(changeSentence(record(), "en")).toBe("base_plate: diameter 6 → 8 mm (4 places). Nothing else changed.");
    expect(changeSentence(record(), "zh-CN")).toBe("base_plate：直径 6 → 8 mm（4 处）。其他部分没有变化。");
  });

  it("distinguishes outer diameter from counterbore depth", () => {
    const change = record({ certainty: "partial", facts: [
      { kind: "diameter", surface: "outer", before: 20, after: 22, unit: "mm" },
      { kind: "counterbore_depth", diameter_mm: 12, before: 2, after: 3.5, count: 2, unit: "mm" },
    ] });
    expect(changeSentence(change, "en")).toBe("Model: outer diameter 20 → 22 mm. Model: Ø12 mm counterbore depth 2 → 3.5 mm (2 places).");
    expect(changeSentence(change, "zh-CN")).toBe("模型：外径 20 → 22 mm。模型：Ø12 mm 沉孔深度 2 → 3.5 mm（2 处）。");
  });

  it.each([
    [3, 10, { removed_shoulder: true }, "shoulder removed", "已移除台阶"],
    [10, 3, { added_shoulder: true }, "shoulder added", "已新增台阶"],
  ] as const)("describes the shoulder when depth changes from %i to %i", (before, after, flags, en, zh) => {
    const change = record({ certainty: "partial", facts: [
      { kind: "counterbore_depth", part: "plate", diameter_mm: 8, before, after, unit: "mm", ...flags },
    ] });
    expect(changeSentence(change, "en")).toBe(`plate: Ø8 mm counterbore depth ${before} → ${after} mm, ${en}.`);
    expect(changeSentence(change, "zh-CN")).toBe(`plate：Ø8 mm 沉孔深度 ${before} → ${after} mm，${zh}。`);
  });

  it.each([
    ["partial evidence", record({ certainty: "partial" }), false],
    ["unknown evidence", record({ certainty: "unknown", facts: [] }), false],
    ["a missing certainty", record({ certainty: undefined }), false],
    ["unexpected parts", record({ unexpected_parts: ["rib_main"] }), false],
    ["an edit the user did not see", record(), true],
  ])("never claims nothing else changed with %s", (_, change, missed) => {
    expect(changeSentence(change, "en", missed)).not.toMatch(/Nothing else|did not change/);
  });

  it("states only the confirmed change when the rest was not verified", () => {
    expect(changeSentence(record({ certainty: "partial" }), "en")).toBe("base_plate: diameter 6 → 8 mm (4 places).");
    expect(changeSentence(record({ certainty: "partial" }), "zh-CN")).toBe("base_plate：直径 6 → 8 mm（4 处）。");
  });

  it("names parts that moved without being asked", () => {
    expect(changeSentence(record({ unexpected_parts: ["rib_main", "boss"] }), "en")).toContain("not asked for: rib_main, boss.");
  });

  it("gives the axis of a move only when the move follows one", () => {
    const move = (after: number[]) => record({ facts: [{ kind: "position", part: "rib", before: [0, 0, 0], after, unit: "mm" }] });
    expect(changeSentence(move([-5, 0, 0]), "en")).toMatch(/^rib: moved 5 mm along −X\./);
    expect(changeSentence(move([3, 4, 0]), "en")).toMatch(/^rib: moved 5 mm\./);
  });

  it("flags faces for review without treating a new ID as a confirmed shape change", () => {
    const faces = record({ certainty: "partial", facts: [], changed_face_ids: ["face_001", "face_002"] });
    expect(changeSentence(faces, "en")).toBe("2 faces flagged for review. Face IDs can change without a shape change.");
    expect(changeSentence(faces, "zh-CN")).toBe("2 个面待核对。形状不变时，面编号也可能改变。");
  });

  it("says how much a part grew when its faces alone are recorded", () => {
    const change = record({ certainty: "partial", facts: [], changed_face_ids: ["face_011"], regression_diff: {
      verdict: "clean", changed: [
        { part: "rib_main", expected: true, size_delta_mm: { x: 0, y: 4, z: -1.5 } },
        { part: "cap", expected: false, size_delta_mm: { x: 1, y: 0, z: 0 } },
      ] }, unexpected_parts: ["cap"] });
    expect(changeSentence(change, "en")).toBe(
      "rib_main: 4 mm larger along Y, 1.5 mm smaller along Z. Also changed, though not asked for: cap.");
    expect(changeSentence(change, "zh-CN")).toMatch(/^rib_main：沿 Y 增大 4 mm、沿 Z 减小 1.5 mm。/);
  });

  it("keeps the warning about unexpected parts alongside a single flagged face", () => {
    const change = record({ certainty: "partial", facts: [], changed_face_ids: ["face_003"], unexpected_parts: ["cap"] });
    expect(changeSentence(change, "en")).toMatch(/^1 face flagged for review.*not asked for: cap\.$/);
    expect(changeSentence(change, "zh-CN")).toContain("这些零件也变了，但不在要求之内：cap。");
  });

  it("counts the changes it leaves out", () => {
    const fact = { kind: "part_added" as const, part: "pin" };
    expect(changeSentence(record({ facts: [fact, fact, fact, fact, fact] }), "en")).toContain("2 more changes.");
  });
});
