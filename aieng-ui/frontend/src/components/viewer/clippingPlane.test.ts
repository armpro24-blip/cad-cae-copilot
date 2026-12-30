import { describe, expect, it, vi } from "vitest";
import * as THREE from "three";

import { assetDisplayTransforms } from "./coordinateFrames";
import type { SolverFieldDescriptor } from "../../types";
import {
  applyClippingPlane,
  buildClipCap,
  buildClipPlane,
  clipCoordinate,
  disposeClipCap,
  removeClippingPlane,
  viewerIsBeyond,
} from "./clippingPlane";

function makeBoxObject(min: number, max: number): THREE.Object3D {
  const geometry = new THREE.BoxGeometry(max - min, max - min, max - min);
  geometry.translate((min + max) / 2, (min + max) / 2, (min + max) / 2);
  const material = new THREE.MeshStandardMaterial();
  return new THREE.Mesh(geometry, material);
}

function makeDescriptor(): SolverFieldDescriptor {
  return {
    field_name: "stress",
    project_id: "p1",
    format: "vertex_json",
    basis: "frd_nearest_node",
    min_value: 0,
    max_value: 100,
    unit: "MPa",
    colormap: "thermal",
    source: "frd",
    values: [0, 50, 100, 25, 75],
    node_coords: [
      [0, 0, 0],
      [10, 0, 0],
      [10, 10, 0],
      [0, 10, 0],
      [5, 5, 10],
    ],
  };
}

describe("clipCoordinate", () => {
  it("maps normalized position to the object bbox along the requested axis", () => {
    const object = makeBoxObject(0, 10);
    expect(clipCoordinate(object, "x", 0)).toBeCloseTo(0);
    expect(clipCoordinate(object, "x", 0.5)).toBeCloseTo(5);
    expect(clipCoordinate(object, "x", 1)).toBeCloseTo(10);
    expect(clipCoordinate(object, "y", 0.25)).toBeCloseTo(2.5);
  });

  it("clamps positions outside [0, 1]", () => {
    const object = makeBoxObject(0, 10);
    expect(clipCoordinate(object, "x", -0.5)).toBeCloseTo(0);
    expect(clipCoordinate(object, "x", 1.5)).toBeCloseTo(10);
  });

  it("returns 0 for an empty object", () => {
    const empty = new THREE.Object3D();
    expect(clipCoordinate(empty, "x", 0.5)).toBe(0);
  });
});

describe("buildClipPlane", () => {
  it("creates a plane at the normalized coordinate with the correct normal", () => {
    const object = makeBoxObject(0, 10);
    const plane = buildClipPlane(object, "y", 0.3, false);
    expect(plane.normal).toEqual(new THREE.Vector3(0, 1, 0));
    // For normal (0,1,0) and point (0,3,0): constant = -3.
    expect(plane.constant).toBeCloseTo(-3);
  });

  it("inverts the plane constant when flipped", () => {
    const object = makeBoxObject(0, 10);
    const plane = buildClipPlane(object, "y", 0.3, true);
    expect(plane.normal).toEqual(new THREE.Vector3(0, -1, 0));
    expect(plane.constant).toBeCloseTo(3);
  });
});

describe("applyClippingPlane / removeClippingPlane", () => {
  it("assigns the plane to every mesh material and removes it on cleanup", () => {
    const object = new THREE.Group();
    const meshA = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial());
    const meshB = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), [
      new THREE.MeshStandardMaterial(),
      new THREE.MeshStandardMaterial(),
    ]);
    object.add(meshA, meshB);

    const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
    applyClippingPlane(object, plane);

    expect(meshA.material.clippingPlanes).toEqual([plane]);
    expect(meshB.material[0].clippingPlanes).toEqual([plane]);
    expect(meshB.material[1].clippingPlanes).toEqual([plane]);

    removeClippingPlane(object);

    expect(meshA.material.clippingPlanes).toEqual([]);
    expect(meshB.material[0].clippingPlanes).toEqual([]);
    expect(meshB.material[1].clippingPlanes).toEqual([]);
  });
});

/** A 10 x 20 x 30 mm model (Z up) as a GLB preview shows it: Y up, in metres. */
function glbBlock(): THREE.Object3D {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(0.01, 0.03, 0.02), new THREE.MeshStandardMaterial());
  mesh.geometry.translate(0.005, 0.015, -0.01);
  assetDisplayTransforms.set(mesh, { isGlb: true, scale: 0.001 });
  return mesh;
}

describe("a GLB preview", () => {
  it("is cut across the model's own axes, in millimetres", () => {
    const block = glbBlock();
    expect(clipCoordinate(block, "y", 0.25)).toBeCloseTo(5);
    expect(clipCoordinate(block, "z", 0.5)).toBeCloseTo(15);
    const plane = buildClipPlane(block, "z", 0.5, false);
    expect(plane.normal.y).toBeCloseTo(1); // Up on the screen.
    expect(plane.distanceToPoint(new THREE.Vector3(0, 0.02, 0))).toBeCloseTo(0.005);
    expect(viewerIsBeyond(block, "y", new THREE.Vector3(0, 0, 1))).toBe(false); // In front: -Y.
    expect(viewerIsBeyond(block, "z", new THREE.Vector3(0, 1, 0))).toBe(true);
  });

  it("shows on the cut the values at the cut", () => {
    const block = glbBlock();
    // The value grows with the height alone.
    const heights = [0, 10, 20, 30];
    const descriptor = {
      ...makeDescriptor(), min_value: 0, max_value: 30, colormap: "grayscale",
      node_coords: heights.map((z) => [5, 10, z]), values: heights,
    } as SolverFieldDescriptor;
    const plane = buildClipPlane(block, "x", 0.5, false);
    const fill = buildClipCap(block, "x", 0.5, plane, descriptor)!.getObjectByName("clip-fill") as THREE.Mesh;
    const { position, color } = fill.geometry.attributes;
    const shades = (up: number) => new Set(Array.from({ length: position.count }, (_, i) => i)
      .filter((i) => Math.abs(position.getY(i) - up) < 1e-6).map((i) => color.getX(i)));
    const [bottom, top] = [[...shades(0)], [...shades(0.03)]];
    expect([bottom.length, top.length]).toEqual([1, 1]);
    expect(top[0]).not.toBeCloseTo(bottom[0]);
    expect(new THREE.Box3().setFromObject(fill).min.x).toBeCloseTo(0.005);
  });
});

describe("buildClipCap", () => {
  const plane = new THREE.Plane(new THREE.Vector3(1, 0, 0), -5);

  it("returns null when the object has no geometry", () => {
    expect(buildClipCap(new THREE.Object3D(), "x", 0.5, plane, makeDescriptor())).toBeNull();
  });

  it("fills the cut plainly when there is no result", () => {
    const fill = buildClipCap(makeBoxObject(0, 10), "x", 0.5, plane)!.getObjectByName("clip-fill") as THREE.Mesh;
    expect(new Set(fill.geometry.attributes.color.array).size).toBe(1);
  });

  it("frees the fill but not the model's geometry", () => {
    const object = makeBoxObject(0, 10) as THREE.Mesh;
    const cap = buildClipCap(object, "x", 0.5, plane, makeDescriptor())!;
    const kept = vi.spyOn(object.geometry, "dispose");
    const freed = vi.spyOn((cap.getObjectByName("clip-fill") as THREE.Mesh).geometry, "dispose");
    disposeClipCap(cap);
    expect(freed).toHaveBeenCalled();
    expect(kept).not.toHaveBeenCalled();
  });
});
