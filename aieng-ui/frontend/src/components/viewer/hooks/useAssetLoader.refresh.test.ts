/** @vitest-environment happy-dom */
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as THREE from "three";

import type { SolverFieldDescriptor } from "../../../types";
import { ownedAssetResources } from "../assetResources";
import { applyFieldColors, applyYNormalizedColors } from "../fieldColors";
import { useAssetLoader } from "./useAssetLoader";

const loaders = vi.hoisted(() => ({ glb: vi.fn(), stl: vi.fn() }));
vi.mock("three/examples/jsm/loaders/GLTFLoader.js", () => ({
  GLTFLoader: vi.fn(function (this: { load: typeof loaders.glb }) { this.load = loaders.glb; }),
}));
vi.mock("three/examples/jsm/loaders/STLLoader.js", () => ({
  STLLoader: vi.fn(function (this: { load: typeof loaders.stl }) { this.load = loaders.stl; }),
}));
vi.mock("../../../api", () => ({ api: { base: "http://localhost:8000" } }));
vi.mock("../camera", () => ({ fitCameraToObject: vi.fn(() => true) }));
vi.mock("../fieldColors", () => ({
  applyYNormalizedColors: vi.fn(),
  applyFieldColors: vi.fn(() => ({ applied: true, bboxStatus: "aligned", warnings: [] })),
}));

function descriptor(overrides: Partial<SolverFieldDescriptor> = {}): SolverFieldDescriptor {
  return {
    project_id: "p1", field_name: "stress", format: "vertex_json", basis: null,
    colormap: "viridis", min_value: 0, max_value: 100, unit: "MPa", source: "frd",
    values: [0, 50, 100], node_coords: [[0, 0, 0], [1, 0, 0], [2, 0, 0]],
    ...overrides,
  };
}

type Props = { descriptor: SolverFieldDescriptor | null; url?: string | null; format?: string };
function mount(initial: Props = { descriptor: descriptor() }) {
  const sceneRef = { current: new THREE.Scene() };
  const cameraRef = { current: new THREE.PerspectiveCamera() };
  const controlsRef = { current: { target: new THREE.Vector3(), update: vi.fn() } };
  const objectRef = { current: null as THREE.Object3D | null };
  const ready = vi.fn();
  const state = vi.fn();
  const hook = renderHook(({ descriptor, url = "/asset.glb", format = "glb" }: Props) =>
    useAssetLoader(sceneRef, cameraRef, controlsRef, objectRef, url, format, descriptor,
      () => ready(), (next) => state(next)), { initialProps: initial });
  return { ...hook, sceneRef, objectRef, ready, state };
}

beforeEach(() => {
  vi.clearAllMocks();
  loaders.glb.mockImplementation((_url, done) => done({ scene: new THREE.Group() }));
  loaders.stl.mockImplementation((_url, done) => done(new THREE.BufferGeometry()));
});
afterEach(cleanup);

it.each<[string, Partial<SolverFieldDescriptor>]>([
  ["values", { values: [0, 75, 100] }],
  ["coordinates", { node_coords: [[0, 0, 0], [1, 1, 0], [2, 0, 0]] }],
])("applies changed %s with identical extrema, counts and coordinate shape", (_kind, change) => {
  const hook = mount();
  const previousObject = hook.objectRef.current;
  const next = descriptor(change);
  hook.rerender({ descriptor: next });
  expect(applyFieldColors).toHaveBeenCalledTimes(2);
  expect(applyFieldColors).toHaveBeenLastCalledWith(
    hook.objectRef.current, next.values, next.node_coords, 0, 100, "viridis", undefined,
  );
  expect(hook.sceneRef.current.children).not.toContain(previousObject);
  expect(hook.sceneRef.current.children).toEqual([hook.objectRef.current]);
});

it("does not reload on unrelated renders/callback changes but reloads for a load-case switch", () => {
  const field = descriptor({ load_case_id: "step-1" });
  const hook = mount({ descriptor: field });
  hook.rerender({ descriptor: field });
  expect(loaders.glb).toHaveBeenCalledTimes(1);
  hook.rerender({ descriptor: { ...field, load_case_id: "step-2" } });
  expect(loaders.glb).toHaveBeenCalledTimes(2);
  expect(applyFieldColors).toHaveBeenCalledTimes(2);
});

it("ignores superseded asset success and failure callbacks", () => {
  loaders.glb.mockImplementation(() => {});
  const hook = mount();
  const old = loaders.glb.mock.calls[0];
  hook.rerender({ descriptor: descriptor({ values: [0, 75, 100] }), url: "/new.glb" });
  const current = new THREE.Group();
  act(() => loaders.glb.mock.calls[1][1]({ scene: current }));
  act(() => { old[1]({ scene: new THREE.Group() }); old[3](new Error("old failure")); });
  expect(hook.objectRef.current).toBe(current);
  expect(hook.sceneRef.current.children).toEqual([current]);
  expect(applyFieldColors).toHaveBeenCalledTimes(1);
  expect(hook.ready).toHaveBeenCalledTimes(1);
  expect(hook.state).toHaveBeenLastCalledWith(expect.objectContaining({ status: "ready" }));
});

it("ignores an asset callback after unmount", () => {
  loaders.glb.mockImplementation(() => {});
  const hook = mount();
  const callback = loaders.glb.mock.calls[0][1];
  hook.unmount();
  act(() => callback({ scene: new THREE.Group() }));
  expect(hook.objectRef.current).toBeNull();
  expect(hook.sceneRef.current.children).toEqual([]);
  expect(hook.ready).not.toHaveBeenCalled();
});

it.each(["glb", "stl"])("preserves %s geometry loading and clearing the overlay", (format) => {
  const hook = mount({ descriptor: descriptor(), format, url: `/asset.${format}` });
  expect(applyFieldColors).toHaveBeenCalledTimes(1);
  hook.rerender({ descriptor: null, format, url: `/asset.${format}` });
  expect(hook.objectRef.current).not.toBeNull();
  expect(hook.sceneRef.current.children).toEqual([hook.objectRef.current]);
  expect(applyFieldColors).toHaveBeenCalledTimes(1);
  hook.unmount();
  expect(hook.objectRef.current).toBeNull();
  expect(hook.sceneRef.current.children).toEqual([]);
});

it("preserves synthetic overlays and reports asset errors", () => {
  mount({ descriptor: descriptor({ basis: "y_normalized", format: "vertex_synthetic", source: "synthetic" }) });
  expect(applyYNormalizedColors).toHaveBeenCalledTimes(1);
  expect(applyFieldColors).not.toHaveBeenCalled();
  loaders.glb.mockImplementation((_url, _done, _progress, fail) => fail(new Error("load failed")));
  const hook = mount();
  expect(hook.state).toHaveBeenLastCalledWith({ status: "error", detail: "load failed" });
});

it("does not load without an asset", () => {
  const hook = mount({ descriptor: null, url: null });
  expect(loaders.glb).not.toHaveBeenCalled();
  expect(hook.state).toHaveBeenLastCalledWith({ status: "idle", detail: "Waiting for preview asset" });
});

function assetPayload() {
  const geometry = new THREE.BufferGeometry();
  const image = { close: vi.fn() };
  const map = new THREE.Texture();
  const normalMap = new THREE.Texture();
  map.source.data = normalMap.source.data = image;
  const material = new THREE.MeshStandardMaterial({ map, normalMap });
  const secondMaterial = new THREE.MeshStandardMaterial({ map });
  const scene = new THREE.Group();
  const mesh = new THREE.Mesh<THREE.BufferGeometry, THREE.Material | THREE.Material[]>(geometry, [material, secondMaterial]);
  const nested = new THREE.Group();
  // Sharing inside one loader result must neither double-dispose nor leak.
  nested.add(new THREE.Mesh(geometry, material));
  scene.add(mesh, nested);
  const disposers = [geometry, material, secondMaterial, map, normalMap].map((resource) =>
    vi.spyOn(resource, "dispose"));
  return { scene, mesh, material, image, disposers };
}

function expectDisposals(payload: ReturnType<typeof assetPayload>, count: number) {
  for (const dispose of payload.disposers) expect(dispose).toHaveBeenCalledTimes(count);
  // Texture sources may be shared outside this asset. Release GPU textures, not source images.
  expect(payload.image.close).not.toHaveBeenCalled();
}

it("releases owned GLB geometry/materials/textures once on equal-metadata replacement and unmount", () => {
  const old = assetPayload();
  const current = assetPayload();
  loaders.glb.mockImplementationOnce((_url, done) => done(old))
    .mockImplementationOnce((_url, done) => done(current));
  const hook = mount();
  expectDisposals(old, 0);
  hook.rerender({ descriptor: descriptor({ values: [0, 75, 100] }) });
  expectDisposals(old, 1);
  expectDisposals(current, 0);
  expect(hook.sceneRef.current.children).toEqual([current.scene]);
  hook.unmount();
  expectDisposals(current, 1);
  expectDisposals(old, 1);
});

it.each(["replacement", "unmount"])("releases a rejected late GLB after %s", (reason) => {
  loaders.glb.mockImplementation(() => {});
  const hook = mount();
  const callback = loaders.glb.mock.calls[0][1];
  const current = assetPayload();
  if (reason === "unmount") hook.unmount();
  else {
    hook.rerender({ descriptor: descriptor(), url: "/new.glb" });
    act(() => loaders.glb.mock.calls[1][1](current));
  }
  const late = assetPayload();
  act(() => callback(late));
  expectDisposals(late, 1);
  expectDisposals(current, 0);
  expect(hook.sceneRef.current.children).toEqual(reason === "unmount" ? [] : [current.scene]);
});

it("releases STL geometry and its created material on replacement and unmount", () => {
  const oldGeometry = new THREE.BufferGeometry();
  const newGeometry = new THREE.BufferGeometry();
  const oldDispose = vi.spyOn(oldGeometry, "dispose");
  const newDispose = vi.spyOn(newGeometry, "dispose");
  loaders.stl.mockImplementationOnce((_url, done) => done(oldGeometry))
    .mockImplementationOnce((_url, done) => done(newGeometry));
  const hook = mount({ descriptor: null, format: "stl", url: "/asset.stl" });
  const oldMaterial = vi.spyOn((hook.objectRef.current as THREE.Mesh<THREE.BufferGeometry, THREE.Material>).material, "dispose");
  hook.rerender({ descriptor: descriptor(), format: "stl", url: "/asset.stl" });
  const newMaterial = vi.spyOn((hook.objectRef.current as THREE.Mesh<THREE.BufferGeometry, THREE.Material>).material, "dispose");
  expect(oldDispose).toHaveBeenCalledTimes(1);
  expect(oldMaterial).toHaveBeenCalledTimes(1);
  expect(newDispose).not.toHaveBeenCalled();
  hook.unmount();
  expect(newDispose).toHaveBeenCalledTimes(1);
  expect(newMaterial).toHaveBeenCalledTimes(1);
});

it.each(["replacement", "unmount"])("releases rejected late STL geometry after %s", (reason) => {
  loaders.stl.mockImplementation(() => {});
  const hook = mount({ descriptor: null, format: "stl", url: "/asset.stl" });
  const callback = loaders.stl.mock.calls[0][1];
  if (reason === "unmount") hook.unmount();
  else hook.rerender({ descriptor: null, format: "stl", url: "/new.stl" });
  const geometry = new THREE.BufferGeometry();
  const dispose = vi.spyOn(geometry, "dispose");
  act(() => callback(geometry));
  expect(dispose).toHaveBeenCalledTimes(1);
  expect(hook.objectRef.current).toBeNull();
  expect(hook.sceneRef.current.children).toEqual([]);
});

it("releases original and initial overlay materials without disposing later borrowed resources", () => {
  const payload = assetPayload();
  const overlay = new THREE.MeshStandardMaterial();
  const overlayDispose = vi.spyOn(overlay, "dispose");
  vi.mocked(applyFieldColors).mockImplementationOnce(() => {
    payload.mesh.material = overlay;
    return { applied: true, bboxStatus: "aligned", warnings: [] };
  });
  loaders.glb.mockImplementationOnce((_url, done) => done(payload));
  const hook = mount();
  // Mimic the deformation hook's shared ghost-material swap after publication.
  const borrowedTexture = new THREE.Texture();
  const borrowedMaterial = new THREE.MeshBasicMaterial({ map: borrowedTexture });
  const borrowedGeometry = new THREE.BufferGeometry();
  const borrowed = [borrowedGeometry, borrowedMaterial, borrowedTexture].map((resource) => vi.spyOn(resource, "dispose"));
  payload.mesh.material = borrowedMaterial;
  payload.mesh.geometry = borrowedGeometry;
  payload.material.map = borrowedTexture;
  hook.sceneRef.current.add(new THREE.Mesh(borrowedGeometry, borrowedMaterial));
  hook.unmount();
  expectDisposals(payload, 1);
  expect(overlayDispose).toHaveBeenCalledTimes(1);
  for (const dispose of borrowed) expect(dispose).not.toHaveBeenCalled();
});

it.each(["replacement", "unmount"])("releases real post-publication colour materials after %s without freeing borrowed ghost resources", async (reason) => {
  const real = await vi.importActual<typeof import("../fieldColors")>("../fieldColors");
  const payload = assetPayload();
  payload.mesh.geometry.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 2, 0, 0], 3));
  loaders.glb.mockImplementationOnce((_url, done) => done(payload));
  const hook = mount();
  const generated: ReturnType<typeof vi.spyOn>[] = [];
  for (const colormap of ["viridis", "grayscale"]) {
    real.applyFieldColors(payload.scene, [0, 50, 100], [[0, 0, 0], [1, 0, 0], [2, 0, 0]], 0, 100, colormap);
    payload.scene.traverse((node) => {
      if (node instanceof THREE.Mesh) generated.push(vi.spyOn(node.material as THREE.Material, "dispose"));
    });
  }
  // The actual deformation hook borrows one shared ghost material in this way.
  const borrowedTexture = new THREE.Texture();
  const ghost = new THREE.MeshBasicMaterial({ map: borrowedTexture, wireframe: true });
  const ghostDispose = vi.spyOn(ghost, "dispose");
  const textureDispose = vi.spyOn(borrowedTexture, "dispose");
  payload.mesh.material = ghost;
  if (reason === "replacement") hook.rerender({ descriptor: descriptor({ values: [0, 75, 100] }) });
  else hook.unmount();
  expect(generated).toHaveLength(4);
  for (const dispose of generated) expect(dispose).toHaveBeenCalledTimes(1);
  expectDisposals(payload, 1);
  expect(ghostDispose).not.toHaveBeenCalled();
  expect(textureDispose).not.toHaveBeenCalled();
});

it("keeps real synthetic colour material allocations in the same asset lifetime", async () => {
  const real = await vi.importActual<typeof import("../fieldColors")>("../fieldColors");
  const payload = assetPayload();
  payload.mesh.geometry.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 1, 0, 2, 0, 0], 3));
  loaders.glb.mockImplementationOnce((_url, done) => done(payload));
  const hook = mount();
  real.applyYNormalizedColors(payload.scene, "viridis");
  const dispose = vi.spyOn(payload.mesh.material as THREE.Material, "dispose");
  hook.unmount();
  expect(dispose).toHaveBeenCalledTimes(1);
  expectDisposals(payload, 1);
});

async function instancedPayload() {
  // A self-contained GLB with one triangle and two translated instances.
  const json = new TextEncoder().encode(JSON.stringify({
    asset: { version: "2.0" },
    extensionsUsed: ["EXT_mesh_gpu_instancing"],
    extensionsRequired: ["EXT_mesh_gpu_instancing"],
    buffers: [{ byteLength: 60 }],
    bufferViews: [
      { buffer: 0, byteOffset: 0, byteLength: 36 },
      { buffer: 0, byteOffset: 36, byteLength: 24 },
    ],
    accessors: [
      { bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 1, 0] },
      { bufferView: 1, componentType: 5126, count: 2, type: "VEC3" },
    ],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 } }] }],
    nodes: [{ mesh: 0, extensions: { EXT_mesh_gpu_instancing: { attributes: { TRANSLATION: 1 } } } }],
    scenes: [{ nodes: [0] }], scene: 0,
  }));
  const jsonLength = Math.ceil(json.length / 4) * 4;
  const glb = new ArrayBuffer(28 + jsonLength + 60);
  const header = new DataView(glb);
  header.setUint32(0, 0x46546c67, true);
  header.setUint32(4, 2, true);
  header.setUint32(8, glb.byteLength, true);
  header.setUint32(12, jsonLength, true);
  header.setUint32(16, 0x4e4f534a, true);
  new Uint8Array(glb).fill(0x20, 20, 20 + jsonLength);
  new Uint8Array(glb).set(json, 20);
  header.setUint32(20 + jsonLength, 60, true);
  header.setUint32(24 + jsonLength, 0x004e4942, true);
  new Float32Array(glb, 28 + jsonLength).set([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 0, 2, 0, 0]);
  const { GLTFLoader } = await vi.importActual<typeof import("three/examples/jsm/loaders/GLTFLoader.js")>(
    "three/examples/jsm/loaders/GLTFLoader.js",
  );
  const { scene } = await new GLTFLoader().parseAsync(glb, "");
  const mesh = scene.children[0];
  expect(mesh).toBeInstanceOf(THREE.InstancedMesh);
  const instances = mesh as THREE.InstancedMesh;
  expect(instances.count).toBe(2);
  const matrix = new THREE.Matrix4();
  instances.getMatrixAt(1, matrix);
  expect(matrix.elements[12]).toBe(2);
  const dispose = vi.fn();
  instances.addEventListener("dispose", dispose);
  return { scene, mesh: instances, dispose };
}

it("disposes imported instanced meshes on replacement and unmount", async () => {
  const old = await instancedPayload();
  const current = await instancedPayload();
  loaders.glb.mockImplementationOnce((_url, done) => done(old))
    .mockImplementationOnce((_url, done) => done(current));
  const hook = mount();
  hook.rerender({ descriptor: descriptor({ values: [0, 75, 100] }) });
  expect(old.dispose).toHaveBeenCalledTimes(1);
  expect(current.dispose).not.toHaveBeenCalled();
  hook.unmount();
  expect(old.dispose).toHaveBeenCalledTimes(1);
  expect(current.dispose).toHaveBeenCalledTimes(1);
});

it.each(["replacement", "unmount"])("disposes an imported late instanced payload after %s", async (reason) => {
  const payload = await instancedPayload();
  loaders.glb.mockImplementation(() => {});
  const hook = mount();
  const callback = loaders.glb.mock.calls[0][1];
  if (reason === "unmount") hook.unmount();
  else hook.rerender({ descriptor: descriptor(), url: "/new.glb" });
  act(() => callback(payload));
  expect(payload.dispose).toHaveBeenCalledTimes(1);
  expect(hook.objectRef.current).toBeNull();
});

it("disposes only initially owned instanced meshes once, preserving later borrowed meshes and resources", async () => {
  const payload = await instancedPayload();
  const geometryDispose = vi.spyOn(payload.mesh.geometry, "dispose");
  const materialDispose = vi.spyOn(payload.mesh.material as THREE.Material, "dispose");
  const owner = ownedAssetResources(payload.scene);
  const geometry = new THREE.BufferGeometry();
  const material = new THREE.MeshBasicMaterial();
  const borrowed = new THREE.InstancedMesh(geometry, material, 1);
  const borrowedDispose = vi.fn();
  borrowed.addEventListener("dispose", borrowedDispose);
  const borrowedGeometry = vi.spyOn(geometry, "dispose");
  const borrowedMaterial = vi.spyOn(material, "dispose");
  payload.scene.add(borrowed);
  payload.mesh.geometry = geometry;
  payload.mesh.material = material;
  owner.dispose();
  owner.dispose();
  expect(payload.dispose).toHaveBeenCalledTimes(1);
  expect(geometryDispose).toHaveBeenCalledTimes(1);
  expect(materialDispose).toHaveBeenCalledTimes(1);
  expect(borrowedDispose).not.toHaveBeenCalled();
  expect(borrowedGeometry).not.toHaveBeenCalled();
  expect(borrowedMaterial).not.toHaveBeenCalled();
});
