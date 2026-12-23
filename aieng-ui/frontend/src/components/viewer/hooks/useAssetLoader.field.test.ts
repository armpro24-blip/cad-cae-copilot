/** @vitest-environment happy-dom */
import { cleanup, renderHook } from "@testing-library/react";
import * as THREE from "three";
import { afterEach, expect, it, vi } from "vitest";

import type { SolverFieldDescriptor } from "../../../types";
import { useAssetLoader } from "./useAssetLoader";
import { useFieldColorOverlay } from "./useFieldColorOverlay";

const load = vi.hoisted(() => vi.fn());
vi.mock("three/examples/jsm/loaders/GLTFLoader.js", () => ({
  GLTFLoader: class { load = load; },
}));
vi.mock("../../../api", () => ({ api: { base: "http://localhost" } }));
afterEach(cleanup);

it("maps translated Y-up GLB vertices to Z-up solver nodes on load and legend updates", () => {
  const asset = new THREE.Group();
  asset.position.set(0.1, 0.02, -0.03);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute([
    0, 0, 0,  0.05, 0, 0,  0, 0, -0.04,  0, 0.01, 0,
  ], 3));
  geometry.setIndex([0, 1, 2, 0, 1, 3, 0, 2, 3]);
  const mesh = new THREE.Mesh(geometry);
  asset.add(mesh);
  load.mockImplementation((_url, done) => done({ scene: asset }));
  const field: SolverFieldDescriptor = {
    project_id: "p", field_name: "stress", basis: "frd_nearest_node", source: "frd",
    format: "vertex_json", min_value: 0, max_value: 100, unit: "MPa", colormap: "grayscale",
    node_coords: [[100, 30, 20], [150, 30, 20], [100, 70, 20], [100, 30, 30]],
    values: [0, 100, 25, 50],
  };
  const object = { current: null as THREE.Object3D | null };
  renderHook(() => useAssetLoader(
    { current: new THREE.Scene() }, { current: new THREE.PerspectiveCamera() },
    { current: { target: new THREE.Vector3(), update: vi.fn() } }, object,
    "/model.glb", "glb", vi.fn(), vi.fn(),
  ));
  const { result: misaligned } = renderHook(() => useFieldColorOverlay(object, field, null, 1));
  // Painting may refine the triangles, so read the colour at each original corner.
  const corners = [0, 1, 2, 3].map((i) => new THREE.Vector3().fromBufferAttribute(geometry.attributes.position, i));
  const reds = () => corners.map((corner) => {
    const { position, color } = mesh.geometry.attributes;
    const at = Array.from({ length: position.count }, (_, i) => i)
      .find((i) => new THREE.Vector3().fromBufferAttribute(position, i).distanceTo(corner) < 1e-6)!;
    return color.getX(at);
  });
  expect(reds()).toEqual([0, 1, 0.25, 0.5]);
  expect(misaligned.current).toBe(false);
  renderHook(() => useFieldColorOverlay(object, field, { clampMax: 50 }, 1));
  expect(reds()).toEqual([0, 1, 0.5, 1]);
});
