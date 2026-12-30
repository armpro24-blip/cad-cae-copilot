import * as THREE from "three";
import { expect, it } from "vitest";

import { addCadEdges } from "./cadEdges";

/** A box as a preview holds it: one mesh per face, in metres. */
function boxPart(size: number): THREE.Group {
  const box = new THREE.BoxGeometry(size, size, size).toNonIndexed();
  const part = new THREE.Group();
  for (let face = 0; face < 6; face += 1) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(
      (box.attributes.position.array as Float32Array).slice(face * 18, face * 18 + 18), 3));
    part.add(new THREE.Mesh(geometry, new THREE.MeshStandardMaterial()));
  }
  return part;
}

const edges = (object: THREE.Object3D) => object.getObjectsByProperty("name", "cad-edges") as THREE.LineSegments[];

it.each([0.002, 3000])("draws the 12 edges of a box of size %d once, where the box is", (size) => {
  const model = new THREE.Group();
  const part = boxPart(size);
  part.position.x = size;
  model.add(part);
  addCadEdges(model);
  const [lines] = edges(model);
  expect(lines.geometry.attributes.position.count).toBe(24);
  const box = new THREE.Box3().setFromObject(lines);
  expect(box.min.x / size).toBeCloseTo(0.5, 3);
  expect(box.max.x / size).toBeCloseTo(1.5, 3);
});

it("leaves the seams of a smooth surface out and lets clicks through", () => {
  const model = new THREE.Group();
  model.add(new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 2, 64, 1, true)));
  addCadEdges(model);
  const [lines] = edges(model);
  expect(lines.geometry.attributes.position.count).toBe(2 * 2 * 64); // The two rims.
  const ray = new THREE.Raycaster(new THREE.Vector3(0, 0, 5), new THREE.Vector3(0, 0, -1));
  expect(ray.intersectObject(lines)).toEqual([]);
});
