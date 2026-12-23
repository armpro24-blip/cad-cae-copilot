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
});
