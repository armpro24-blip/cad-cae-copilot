import * as THREE from "three";
import { expect, it } from "vitest";

import type { BrepGraphSnapshot } from "../../appTypes";
import { displayToModelPoint, inGlbFrame } from "./coordinateFrames";
import { buildFaceIdentityMaps } from "./faceIdentity";
import { createFaceHighlightMesh } from "./highlights";

const frame = { isGlb: true, scale: 0.001 };
/** A 100 x 60 x 8 mm plate on Z = 0, in the frame of an imported STEP preview: one merged mesh, Z-up, mm. */
const plate = () => {
  const scene = new THREE.Group();
  scene.add(new THREE.Mesh(new THREE.BoxGeometry(100, 60, 8).translate(0, 0, 4)));
  return inGlbFrame({ scene, asset: { generator: "https://github.com/mikedh/trimesh" } });
};
const top = { bounding_box: [-50, -30, 8, 50, 30, 8], center: [0, 0, 8], normal: [0, 0, 1], surface_type: "plane", body_id: "b" };
const bottom = { ...top, bounding_box: [-50, -30, 0, 50, 30, 0], center: [0, 0, 0], normal: [0, 0, -1] };
const brep = { faces: { top, bottom } } as unknown as BrepGraphSnapshot;

it("stands an imported model upright and turns a click into its model point", () => {
  const object = plate();
  const ray = new THREE.Raycaster(new THREE.Vector3(0.02, 1, 0.01), new THREE.Vector3(0, -1, 0));
  object.updateMatrixWorld(true);
  const hit = displayToModelPoint(ray.intersectObject(object, true)[0].point, frame);
  expect(hit.toArray().map((value) => Math.round(value * 1000) / 1000)).toEqual([20, -10, 8]);
});

it("leaves a preview that already has the common frame alone", () => {
  const scene = new THREE.Group();
  expect(inGlbFrame({ scene, asset: { generator: "Open CASCADE Technology 7.8" } })).toBe(scene);
});

it("does not take one merged mesh for a single face", () => {
  expect(buildFaceIdentityMaps(plate(), brep, frame)).toBeNull();
});

it("highlights only the selected side of a thin plate", () => {
  const highlight = createFaceHighlightMesh(plate(), brep.faces.top, frame)!;
  const heights = new THREE.Box3().setFromObject(highlight);
  expect([heights.min.y, heights.max.y].map((value) => value.toFixed(3))).toEqual(["0.008", "0.008"]);
});

it("tells two faces with the same centre apart", () => {
  const face = (id: string, size: number) => ({
    id, body_id: "b", center: [0, 0, 0], bounding_box: [-size / 2, -size / 2, 0, size / 2, size / 2, 0], area_mm2: size * size,
  });
  // One solid as OCCT writes it: Y-up metres, one piece per face, in another order than the topology.
  const solid = new THREE.Group();
  const [small, large] = [10, 80].map((size) =>
    new THREE.Mesh(new THREE.PlaneGeometry(size / 1000, size / 1000).rotateX(-Math.PI / 2)));
  solid.add(small, large);
  const maps = buildFaceIdentityMaps(solid, { faces: { f1: face("f1", 80), f2: face("f2", 10) } } as unknown as BrepGraphSnapshot, frame)!;
  expect([small, large].map((piece) => maps.primitiveToFace.get(piece)?.pointer)).toEqual(["@face:f2", "@face:f1"]);
});
