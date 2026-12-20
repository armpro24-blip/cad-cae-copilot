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
  asset.add(new THREE.Mesh(geometry));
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
    "/model.glb", "glb", field, vi.fn(), vi.fn(),
  ));
  const reds = () => [0, 1, 2, 3].map(i => geometry.attributes.color.getX(i));
  expect(reds()).toEqual([0, 1, 0.25, 0.5]);
  expect(field.bbox_status).toBe("aligned");
  renderHook(() => useFieldColorOverlay(object, field, { clampMax: 50 }, 1));
  expect(reds()).toEqual([0, 1, 0.5, 1]);
});
