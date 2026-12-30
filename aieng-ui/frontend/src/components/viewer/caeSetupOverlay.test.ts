/**
 * @vitest-environment happy-dom
 */
import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { buildCaeSetupGroup } from "./caeSetupOverlay";
import { fitCameraToObject } from "./camera";
import { IDENTITY_TRANSFORM } from "./coordinateFrames";
import type { CaeSetupOverlayResponse } from "../../types";

function makeOverlay(): CaeSetupOverlayResponse {
  return {
    available: true,
    project_id: "p1",
    loads: [
      {
        id: "load_1",
        type: "force",
        value_n: 100,
        direction: [0, 0, -1],
        face_ids: ["face_load"],
        faces: [
          {
            face_id: "face_load",
            center_mm: [1, 0, 0],
            normal: [0, 0, 1],
            surface_type: "plane",
            stale: false,
          },
        ],
      },
    ],
    constraints: [
      {
        id: "bc_1",
        type: "fixed",
        face_ids: ["face_fixed"],
        faces: [
          {
            face_id: "face_fixed",
            center_mm: [0, 1, 0],
            normal: [0, 1, 0],
            surface_type: "plane",
            stale: false,
          },
        ],
      },
    ],
  };
}

function makeCubeObject(): THREE.Object3D {
  const geometry = new THREE.BoxGeometry(2, 2, 2);
  const material = new THREE.MeshStandardMaterial();
  const mesh = new THREE.Mesh(geometry, material);
  return mesh;
}

describe("buildCaeSetupGroup", () => {
  it("anchors STEP loads and supports on material, not the hole or origin", () => {
    const setup = makeOverlay();
    const ring = new THREE.Mesh(new THREE.RingGeometry(3, 5, 32));
    ring.position.z = 8;
    const plane = { normal: [0, 0, 1], bounding_box_mm: [-5, -5, 8, 5, 5, 8] };
    Object.assign(setup.loads![0].faces![0], plane, { center_mm: null });
    Object.assign(setup.constraints![0].faces![0], plane, { center_mm: [0, 0, 8] });
    const group = buildCaeSetupGroup(setup, new Map(), ring, null, IDENTITY_TRANSFORM);
    const label = group.getObjectByProperty("type", "Sprite")!;
    const cone = group.children.flatMap(child => child.children)
      .find(child => child instanceof THREE.Mesh && child.geometry instanceof THREE.ConeGeometry)!;
    for (const { x, y } of [label.position, cone.position]) {
      expect(Math.hypot(x, y)).toBeGreaterThan(3);
      expect(Math.hypot(x, y)).toBeLessThan(5);
    }
    expect(cone.position.z).toBeCloseTo(8, 1);
    expect(label.position.z).toBeGreaterThan(8);
  });

  it("draws one load on two faces with two arrows and one size", () => {
    const setup = makeOverlay();
    const [face] = setup.loads![0].faces!;
    setup.loads![0].faces = [face, { ...face, face_id: "face_load_2", center_mm: [-1, 0, 0] }];
    const group = buildCaeSetupGroup(setup, new Map(), makeCubeObject(), null, IDENTITY_TRANSFORM);
    expect(group.getObjectsByProperty("type", "ArrowHelper").length || group.getObjectsByProperty("type", "Line").length).toBe(2);
    expect(group.getObjectsByProperty("type", "Sprite")).toHaveLength(1);
  });

  it("points down at a reviewed plate with the label above the load, clear of the center", () => {
    const plate = new THREE.Mesh(new THREE.BoxGeometry(180, 120, 10));
    const camera = new THREE.PerspectiveCamera(45, 1.8);
    fitCameraToObject(camera, { target: new THREE.Vector3(), update() {} }, plate);
    camera.updateMatrixWorld();
    for (const y of [-42, 42]) {
      const setup = makeOverlay();
      const face = [-70, y, 0];
      setup.loads![0].faces![0].center_mm = face;
      const group = buildCaeSetupGroup(setup, new Map(), plate, null, IDENTITY_TRANSFORM);
      const label = group.getObjectByProperty("type", "Sprite")!;
      const anchor = label.position.clone().project(camera);
      const tip = new THREE.Vector3(...face).project(camera);
      expect(anchor.y).toBeGreaterThan(tip.y + 0.1);
      expect(anchor.y).toBeLessThan(0.9);
      expect(anchor.x).toBeLessThan(-0.2);
      expect(anchor.x).toBeGreaterThan(-0.9);
    }
  });

  it("creates load arrows and constraint glyphs", () => {
    const object = makeCubeObject();
    const group = buildCaeSetupGroup(makeOverlay(), new Map(), object, null, IDENTITY_TRANSFORM);
    expect(group.children.length).toBeGreaterThan(0);
  });

  it("highlights bound faces when primitive map is provided", () => {
    const object = makeCubeObject();
    const prim = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial());
    object.add(prim);
    const faceMeshes = new Map<string, THREE.Mesh[]>([["face_load", [prim]]]);
    const group = buildCaeSetupGroup(makeOverlay(), faceMeshes, object, null, IDENTITY_TRANSFORM);
    const overlays = group.children.filter((c) => c instanceof THREE.Mesh);
    expect(overlays.length).toBeGreaterThan(0);
  });
});
