import { describe, expect, it } from "vitest";

import type { CaeSetupOverlayResponse } from "../types";
import { setupItems } from "./modelTree";

const support = (id: string, face: string, selector: string) =>
  ({ id, type: "fixed", selector, face_ids: [face], faces: [] });

function supportsOf(constraints: unknown[]) {
  return setupItems({ loads: [], constraints } as unknown as CaeSetupOverlayResponse);
}

describe("setupItems", () => {
  it("distinguishes identical loads by declared feature without changing selection", () => {
    const force = { value_n: 25, direction: [0, 0, -1] };
    const items = setupItems({ available: true, loads: [
      { ...force, id: "a", target_feature: "rear_pad", face_ids: ["f2"] },
      { ...force, id: "b", target_feature: "front_pad", face_ids: ["f1"] },
    ] });
    expect(items).toMatchObject([
      { label: "25 N −Z", brief: "rear_pad", detail: "rear_pad · f2 · a", pointer: "a", faceIds: ["f2"] },
      { label: "25 N −Z", brief: "front_pad", detail: "front_pad · f1 · b", pointer: "b", faceIds: ["f1"] },
    ]);
  });

  it("keeps face warnings visible on named targets and gravity on the whole part", () => {
    const items = setupItems({ available: true, loads: [
      { id: "l", target_feature: "lug" },
      { type: "gravity", target_feature: "lug" },
    ], constraints: [
      { id: "s", target_feature: "base", face_ids: ["old"], faces: [{ face_id: "old", stale: true }] },
      { target_feature: "base", face_ids: ["f"] },
    ] });
    expect(items).toMatchObject([
      { brief: "face not resolved, lug", detail: "lug · face not resolved · l" },
      { brief: "whole part", detail: "whole part" },
      { brief: "face changed, base", detail: "base · face changed · s" },
      { brief: "base" },
    ]);
  });

  it("shows one support per phrase and keeps every id and face behind it", () => {
    const [holes, ...rest] = supportsOf([
      { ...support("bc_001", "face_003", "bolt holes"), target_feature: "left" },
      { ...support("bc_002", "face_004", "bolt holes"), target_feature: "right" },
    ]);
    expect(holes.brief).toBe("bolt holes");
    expect(rest).toEqual([]);
    expect(holes.label).toMatch(/\(2\)$/);
    expect(holes.faceIds).toEqual(["face_003", "face_004"]);
    for (const id of ["bc_001", "bc_002"]) {
      expect(holes.pointer).toContain(id);
      expect(holes.detail).toContain(id);
    }
  });

  it("keeps supports from different phrases apart", () => {
    expect(supportsOf([support("bc_001", "face_003", "left"), support("bc_002", "face_004", "right")])).toHaveLength(2);
  });
});
