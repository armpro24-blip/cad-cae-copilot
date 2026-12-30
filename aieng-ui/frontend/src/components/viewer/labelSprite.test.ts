/** @vitest-environment happy-dom */
import * as THREE from "three";
import { expect, it } from "vitest";

import { createLabelSprite, layoutLabels } from "./labelSprite";

function label(group: THREE.Group, aspect: number) {
  const sprite = createLabelSprite("value");
  const canvas = document.createElement("canvas");
  canvas.width = 64 * aspect;
  canvas.height = 64;
  sprite.material.map = new THREE.CanvasTexture(canvas);
  group.add(sprite);
  return sprite;
}

function layout(groups: THREE.Group[], size: number, x = 0) {
  const camera = new THREE.PerspectiveCamera(90, 1, 0.1, 100);
  camera.position.set(x, 0, x ? 0 : 10);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  groups.forEach(group => group.updateMatrixWorld());
  layoutLabels(camera, size, size, groups);
}

it("separates projected callouts across groups and restores the normal offset when space returns", () => {
  const groups = [new THREE.Group(), new THREE.Group()];
  const peak = label(groups[0], 5);
  const load = label(groups[1], 2);
  load.position.x = 2.5;
  // 50 CSS px apart at 400px, 100px apart at 800px, coincident from the side.
  layout(groups, 400);
  expect(Math.abs(load.center.y - peak.center.y)).toBeGreaterThan(1);
  layout(groups, 800);
  expect(load.center.y).toBeCloseTo(-0.35);
  expect(peak.center.y).toBeCloseTo(-0.35);
  expect(load.scale.y * 400).toBeCloseTo(22);
  layout(groups, 800, 10);
  expect(Math.abs(load.center.y - peak.center.y)).toBeGreaterThan(1);
  expect(load.position.toArray()).toEqual([2.5, 0, 0]);
  expect(peak.position.toArray()).toEqual([0, 0, 0]);
});

it("fits three coincident labels near the top edge and ignores hidden groups", () => {
  const group = new THREE.Group();
  group.position.y = 9.5;
  const labels = [1, 2, 3].map(aspect => label(group, aspect));
  const hidden = new THREE.Group();
  hidden.position.copy(group.position);
  hidden.visible = false;
  label(hidden, 2);
  layout([hidden, group], 400);
  const rows = labels.map(sprite => sprite.center.y);
  expect(rows[0]).toBeCloseTo(1.35);
  expect(rows[1] - rows[0]).toBeGreaterThan(1);
  expect(rows[2] - rows[1]).toBeGreaterThan(1);
});

it("hides an optional value that would crowd another one, until there is room", () => {
  const group = new THREE.Group();
  const peak = label(group, 5);
  const lower = label(group, 5);
  lower.position.x = 2.5;
  lower.userData.optional = true;
  layout([group], 400);
  expect(lower.material.opacity).toBe(0);
  expect(peak.center.y).toBeCloseTo(-0.35);
  layout([group], 1600);
  expect(lower.material.opacity).toBe(1);
});
