import { describe, expect, it } from "vitest";

import type { CaeSetupOverlayResponse } from "../types";
import { setupItems } from "./modelTree";

const support = (id: string, face: string, selector: string) =>
  ({ id, type: "fixed", selector, face_ids: [face], faces: [] });

function supportsOf(constraints: unknown[]) {
  return setupItems({ loads: [], constraints } as unknown as CaeSetupOverlayResponse);
}

describe("setupItems", () => {
  it("shows one support per phrase and keeps every id and face behind it", () => {
    const [holes, ...rest] = supportsOf([support("bc_001", "face_003", "bolt holes"), support("bc_002", "face_004", "bolt holes")]);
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
