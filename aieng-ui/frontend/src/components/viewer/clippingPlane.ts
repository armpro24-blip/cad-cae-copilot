import * as THREE from "three";

import type { FieldOverlayConfig, SolverFieldDescriptor } from "../../types";
import {
  assetDisplayTransforms, displayToModelPoint, IDENTITY_TRANSFORM, modelToDisplayVec, type DisplayTransform,
} from "./coordinateFrames";
import { buildUniformGrid, nearestNodeIndex, normalizeFieldValue, sampleColormap } from "./fieldColors";

export type ClipAxis = "x" | "y" | "z";

const AXIS_INDEX: Record<ClipAxis, number> = { x: 0, y: 1, z: 2 };
const PLAIN = new THREE.Color(0x888888);

const frameOf = (object: THREE.Object3D): DisplayTransform => assetDisplayTransforms.get(object) ?? IDENTITY_TRANSFORM;

/** The bounds of a displayed object along the model's own axes. */
function modelBounds(object: THREE.Object3D): THREE.Box3 {
  const shown = new THREE.Box3().setFromObject(object);
  if (shown.isEmpty()) return shown;
  const frame = frameOf(object);
  return new THREE.Box3().setFromPoints([displayToModelPoint(shown.min, frame), displayToModelPoint(shown.max, frame)]);
}

/** Map a position [0, 1] along a model axis to the model coordinate there. */
export function clipCoordinate(object: THREE.Object3D, axis: ClipAxis, position: number): number {
  const box = modelBounds(object);
  if (box.isEmpty()) return 0;
  const idx = AXIS_INDEX[axis];
  return THREE.MathUtils.lerp(box.min.getComponent(idx), box.max.getComponent(idx), THREE.MathUtils.clamp(position, 0, 1));
}

/** Whether the half nearer the viewer lies at the high end of a model axis. */
export function viewerIsBeyond(object: THREE.Object3D, axis: ClipAxis, eye: THREE.Vector3): boolean {
  const idx = AXIS_INDEX[axis];
  return displayToModelPoint(eye, frameOf(object)).getComponent(idx) > clipCoordinate(object, axis, 0.5);
}

/** The plane that keeps what lies beyond `position` on a model axis, or with `flip` what lies before it. */
export function buildClipPlane(object: THREE.Object3D, axis: ClipAxis, position: number, flip: boolean): THREE.Plane {
  const frame = frameOf(object);
  const onAxis = (value: number) => {
    const point = new THREE.Vector3().setComponent(AXIS_INDEX[axis], value);
    return modelToDisplayVec(point.x, point.y, point.z, frame);
  };
  return new THREE.Plane().setFromNormalAndCoplanarPoint(
    onAxis(flip ? -1 : 1).normalize(), onAxis(clipCoordinate(object, axis, position)));
}

/**
 * Apply a clipping plane to every mesh material under `object`.
 */
export function applyClippingPlane(object: THREE.Object3D, plane: THREE.Plane): void {
  object.traverse((node) => {
    if (!(node instanceof THREE.Mesh || node instanceof THREE.LineSegments)) return;
    const materials = Array.isArray(node.material) ? node.material : [node.material];
    for (const material of materials) {
      material.clippingPlanes = [plane];
    }
  });
}

/**
 * Remove clipping planes from every mesh material under `object`.
 */
export function removeClippingPlane(object: THREE.Object3D): void {
  object.traverse((node) => {
    if (!(node instanceof THREE.Mesh || node instanceof THREE.LineSegments)) return;
    const materials = Array.isArray(node.material) ? node.material : [node.material];
    for (const material of materials) {
      material.clippingPlanes = [];
    }
  });
}

/**
 * Fill the cut, in the colours of the active field or plain grey without one.
 *
 * The fill is a sheet over the whole cut plane, drawn only where the plane runs through material.
 * There, and only there, a line of sight crosses unequal numbers of front and back faces.
 */
export function buildClipCap(
  object: THREE.Object3D,
  axis: ClipAxis,
  position: number,
  plane: THREE.Plane,
  descriptor?: SolverFieldDescriptor | null,
  config?: FieldOverlayConfig | null,
): THREE.Group | null {
  const box = modelBounds(object);
  if (box.isEmpty()) return null;
  const size = box.getSize(new THREE.Vector3());
  const idx = AXIS_INDEX[axis];
  const [u, v] = [0, 1, 2].filter((each) => each !== idx);
  const width = size.getComponent(u);
  const height = size.getComponent(v);
  if (!(width > 0) || !(height > 0)) return null;

  const cell = size.length() / 100;
  const sheet = new THREE.PlaneGeometry(width, height, Math.ceil(width / cell), Math.ceil(height / cell));
  const points = sheet.attributes.position;
  const center = box.getCenter(new THREE.Vector3()).setComponent(idx, clipCoordinate(object, axis, position));
  const values = descriptor?.values;
  const nodeCoords = descriptor?.node_coords;
  const coloured = Boolean(descriptor && values?.length && nodeCoords?.length);
  const grid = coloured ? buildUniformGrid(nodeCoords!) : null;
  const colors = new Float32Array(points.count * 3);
  const frame = frameOf(object);
  for (let i = 0; i < points.count; i++) {
    const point = center.clone();
    point.setComponent(u, center.getComponent(u) + points.getX(i));
    point.setComponent(v, center.getComponent(v) + points.getY(i));
    let color = PLAIN;
    if (grid) {
      const value = values![nearestNodeIndex(point.x, point.y, point.z, grid, nodeCoords!)] ?? descriptor!.min_value;
      const t = normalizeFieldValue(value, descriptor!.min_value, descriptor!.max_value, config ?? null);
      if (t !== null) color = sampleColormap(t, config?.colormap ?? descriptor!.colormap);
    }
    colors.set([color.r, color.g, color.b], i * 3);
    const shown = modelToDisplayVec(point.x, point.y, point.z, frame);
    points.setXYZ(i, shown.x, shown.y, shown.z);
  }
  sheet.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  sheet.computeVertexNormals();

  const group = new THREE.Group();
  group.name = "clip-cap";
  const count = (side: THREE.Side, operation: THREE.StencilOp) => new THREE.MeshBasicMaterial({
    side, clippingPlanes: [plane], colorWrite: false, depthWrite: false, depthTest: false,
    stencilWrite: true, stencilFunc: THREE.AlwaysStencilFunc,
    stencilFail: operation, stencilZFail: operation, stencilZPass: operation,
  });
  const counters = [
    count(THREE.BackSide, THREE.IncrementWrapStencilOp),
    count(THREE.FrontSide, THREE.DecrementWrapStencilOp),
  ];
  object.updateWorldMatrix(true, true);
  object.traverse((node) => {
    if (!(node instanceof THREE.Mesh)) return;
    for (const material of counters) {
      const counter = new THREE.Mesh(node.geometry, material);
      counter.matrixAutoUpdate = false;
      counter.matrix.copy(node.matrixWorld);
      counter.renderOrder = 1;
      group.add(counter);
    }
  });
  const fill = new THREE.Mesh(sheet, new THREE.MeshStandardMaterial({
    vertexColors: true, side: THREE.DoubleSide, metalness: 0.1, roughness: 0.65,
    stencilWrite: true, stencilRef: 0, stencilFunc: THREE.NotEqualStencilFunc,
  }));
  fill.name = "clip-fill";
  fill.renderOrder = 2;
  group.add(fill);
  return group;
}

/** Free what `buildClipCap` made. The counted geometry belongs to the model. */
export function disposeClipCap(group: THREE.Group): void {
  for (const mesh of group.children as THREE.Mesh[]) {
    if (mesh.name === "clip-fill") mesh.geometry.dispose();
    (mesh.material as THREE.Material).dispose();
  }
}
