import { expect, test } from "vitest";
import * as THREE from "three";

import { fitCameraToObject } from "./camera";

function controls() {
  return {
    target: new THREE.Vector3(),
    update: () => undefined,
  };
}

test("fits meter-scaled GLB geometry using its real dimensions", () => {
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
  const object = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.02, 0.01));

  expect(fitCameraToObject(camera, controls(), object)).toBe(true);
  expect(camera.position.length()).toBeLessThan(0.5);
  expect(camera.near).toBeLessThan(0.01);
});

test("rejects objects without geometry bounds", () => {
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
  expect(fitCameraToObject(camera, controls(), new THREE.Group())).toBe(false);
});

test.each([
  [180, 120, 10, 1.8],
  [0.2, 0.01, 0.14, 1.1],
  [2, 2, 2, 0.6],
  [1, 25, 4, 2],
  [60, 2, 2, 1],
])("fits saved review %s × %s × %s in aspect %s", (x, y, z, aspect) => {
  const camera = new THREE.PerspectiveCamera(45, aspect);
  const object = new THREE.Mesh(new THREE.BoxGeometry(x, y, z));
  object.position.set(1, -3, 5);
  const orbit = controls();
  expect(fitCameraToObject(camera, orbit, object, true)).toBe(true);
  expect(orbit.target).toEqual(object.position);
  camera.updateMatrixWorld();
  const position = object.geometry.getAttribute("position");
  let extent = 0;
  for (let i = 0; i < position.count; i++) {
    const corner = new THREE.Vector3().fromBufferAttribute(position, i).add(object.position).project(camera);
    expect(Math.abs(corner.z)).toBeLessThan(1);
    extent = Math.max(extent, Math.abs(corner.x), Math.abs(corner.y));
  }
  expect(extent).toBeGreaterThan(0.75);
  expect(extent).toBeLessThan(0.85);
});
