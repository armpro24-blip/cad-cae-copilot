import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { IDENTITY_TRANSFORM, modelToDisplayVec, viewAxes } from "./coordinateFrames";

describe("viewAxes", () => {
  it.each([["GLB", { scale: 0.001, isGlb: true }], ["STL", IDENTITY_TRANSFORM]])("gives model directions in the front view of a %s preview", (_, transform) => {
    const camera = new THREE.PerspectiveCamera();
    camera.up.copy(modelToDisplayVec(0, 0, 1, transform)).normalize();
    camera.position.copy(modelToDisplayVec(0, -100, 0, transform));
    camera.lookAt(0, 0, 0);
    expect(viewAxes(camera, transform)).toEqual({ right: [1, 0, 0], up: [0, 0, 1] });
  });

  it("keeps oblique directions precise enough for the backend, which allows 1e-4", () => {
    const camera = new THREE.PerspectiveCamera();
    camera.position.set(0.31, 0.27, 0.43);
    camera.lookAt(0, 0, 0);
    const { right, up } = viewAxes(camera, { scale: 0.001, isGlb: true });
    expect(Math.abs(Math.hypot(...right) - 1)).toBeLessThan(1e-5);
    expect(Math.abs(Math.hypot(...up) - 1)).toBeLessThan(1e-5);
    expect(Math.abs(right[0] * up[0] + right[1] * up[1] + right[2] * up[2])).toBeLessThan(1e-5);
  });
});
