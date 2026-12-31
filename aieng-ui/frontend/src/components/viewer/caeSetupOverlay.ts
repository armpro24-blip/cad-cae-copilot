import * as THREE from "three";

import type { CaeSetupOverlayConstraint, CaeSetupOverlayFace, CaeSetupOverlayLoad, CaeSetupOverlayResponse } from "../../types";
import type { BrepFaceEntity, BrepGraphSnapshot } from "../../appTypes";
import { modelToDisplayVec, type DisplayTransform } from "./coordinateFrames";
import { createFaceHighlightMesh, disposeHighlightObject } from "./highlights";
import { createLabelSprite } from "./labelSprite";

const LOAD_COLOR = 0xf87171;      // red-400
const CONSTRAINT_COLOR = 0x60a5fa; // blue-400
const STALE_COLOR = 0xfacc15;     // amber-300

function makeOverlayMaterial(color: number, opacity = 0.55): THREE.MeshBasicMaterial {
  return new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity,
    depthTest: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: -4,
    polygonOffsetUnits: -4,
  });
}

function createColoredPrimitiveOverlay(prim: THREE.Mesh, color: number): THREE.Mesh {
  const mesh = new THREE.Mesh(prim.geometry.clone(), makeOverlayMaterial(color));
  prim.updateMatrixWorld(true);
  mesh.matrixAutoUpdate = false;
  mesh.matrix.copy(prim.matrixWorld);
  mesh.matrixWorldNeedsUpdate = true;
  mesh.renderOrder = 950;
  return mesh;
}

function createColoredFaceHighlightMesh(
  object: THREE.Object3D,
  face: BrepFaceEntity,
  transform: DisplayTransform,
  color: number,
): THREE.Mesh | null {
  const mesh = createFaceHighlightMesh(object, face, transform);
  if (!mesh) return null;
  mesh.material = makeOverlayMaterial(color);
  return mesh;
}

function modelVecToThree(arr: number[] | null | undefined): THREE.Vector3 | null {
  if (!arr || arr.length !== 3) return null;
  return new THREE.Vector3(arr[0], arr[1], arr[2]);
}

function displayCenter(face: CaeSetupOverlayFace, transform: DisplayTransform): THREE.Vector3 | null {
  const c = modelVecToThree(face.center_mm);
  if (!c) return null;
  return modelToDisplayVec(c.x, c.y, c.z, transform);
}

function displayDirection(dir: number[] | null | undefined, transform: DisplayTransform): THREE.Vector3 | null {
  const d = modelVecToThree(dir);
  if (!d) return null;
  return modelToDisplayVec(d.x, d.y, d.z, transform).normalize();
}

function displayNormal(face: CaeSetupOverlayFace, transform: DisplayTransform): THREE.Vector3 | null {
  return displayDirection(face.normal, transform);
}

function createLoadArrow(
  origin: THREE.Vector3,
  load: CaeSetupOverlayLoad,
  transform: DisplayTransform,
  scaleHint: number,
  labelled: boolean,
): THREE.Object3D {
  const group = new THREE.Group();
  const dir = displayDirection(load.direction, transform);
  const magnitude = typeof load.value_n === "number" ? load.value_n : 0;
  const maxLength = scaleHint * 0.18;
  const length = magnitude > 0 ? Math.min(Math.max(magnitude * scaleHint * 0.05, scaleHint * 0.04), maxLength) : scaleHint * 0.12;
  const headLength = Math.min(length * 0.25, scaleHint * 0.05);
  const headWidth = headLength * 0.6;

  if (dir && dir.length() > 0.001) {
    // Point into the loaded face, leaving the tail clear for the callout.
    origin.addScaledVector(dir, -length);
    const arrow = new THREE.ArrowHelper(dir, origin, length, LOAD_COLOR, headLength, headWidth);
    arrow.renderOrder = 1100;
    group.add(arrow);
  }

  const text = load.label ?? (magnitude > 0 ? `${magnitude.toPrecision(3)} N` : null);
  if (text && labelled) {
    const label = createLabelSprite(text);
    label.position.copy(origin);
    group.add(label);
  }

  return group;
}

function createConstraintGlyph(
  center: THREE.Vector3,
  face: CaeSetupOverlayFace,
  transform: DisplayTransform,
  scaleHint: number,
): THREE.Object3D {
  const group = new THREE.Group();
  const normal = displayNormal(face, transform) ?? new THREE.Vector3(0, 1, 0);
  const size = scaleHint * 0.05;

  const geometry = new THREE.ConeGeometry(size * 0.4, size, 8);
  const material = new THREE.MeshBasicMaterial({ color: CONSTRAINT_COLOR, transparent: true, opacity: 0.85, depthTest: false });
  const cone = new THREE.Mesh(geometry, material);
  cone.renderOrder = 1100;

  // Orient cone so its axis aligns with -normal (glyph points into the fixed face).
  const target = center.clone().sub(normal);
  cone.position.copy(center);
  cone.lookAt(target);
  cone.rotateX(Math.PI / 2);
  group.add(cone);

  return group;
}

function createStaleMarker(center: THREE.Vector3, scaleHint: number): THREE.Object3D {
  const geometry = new THREE.SphereGeometry(scaleHint * 0.03, 8, 8);
  const material = new THREE.MeshBasicMaterial({ color: STALE_COLOR, transparent: true, opacity: 0.9 });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.position.copy(center);
  mesh.renderOrder = 1100;
  return mesh;
}

function computeScaleHint(object: THREE.Object3D): number {
  const box = new THREE.Box3().setFromObject(object);
  const size = new THREE.Vector3().subVectors(box.max, box.min);
  const maxDim = Math.max(size.x, size.y, size.z);
  return Number.isFinite(maxDim) && maxDim > 0 ? maxDim : 1;
}

function brepFaceFromOverlay(face: CaeSetupOverlayFace): BrepFaceEntity | null {
  if (!face.face_id) return null;
  return {
    id: face.face_id,
    pointer: `@face:${face.face_id}`,
    kind: "face",
    center: face.center_mm ?? null,
    normal: face.normal ?? null,
    bounding_box: face.bounding_box_mm ?? null,
    surface_type: face.surface_type ?? null,
  } as BrepFaceEntity;
}

export function buildCaeSetupGroup(
  overlay: CaeSetupOverlayResponse,
  faceMeshes: Map<string, THREE.Mesh[]>,
  object: THREE.Object3D,
  brepSnapshot: BrepGraphSnapshot | null,
  transform: DisplayTransform,
): THREE.Group {
  const group = new THREE.Group();
  group.name = "cae-setup-overlay";
  const scaleHint = computeScaleHint(object);

  function highlight(face: CaeSetupOverlayFace, color: number) {
    const meshes: THREE.Mesh[] = [];
    if (faceMeshes.size > 0) {
      for (const prim of faceMeshes.get(face.face_id) ?? []) {
        meshes.push(createColoredPrimitiveOverlay(prim, color));
      }
    } else {
      const bf = brepFaceFromOverlay(face);
      const mesh = bf && createColoredFaceHighlightMesh(object, bf, transform, color);
      if (mesh) meshes.push(mesh);
    }
    for (const mesh of meshes) group.add(mesh);
    const center = displayCenter(face, transform);
    if (face.surface_type?.toLowerCase() !== "plane") return center;

    // STEP may omit the center, or its area centroid may lie in a hole.
    // Keep an on-face center; otherwise use the largest triangle's interior.
    const triangle = new THREE.Triangle();
    let area = 0;
    let anchor = center;
    for (const mesh of meshes) {
      const { index, attributes: { position } } = mesh.geometry;
      const vertex = (target: THREE.Vector3, i: number) =>
        target.fromBufferAttribute(position, index ? index.getX(i) : i).applyMatrix4(mesh.matrix);
      for (let i = 0; i < (index ?? position).count; i += 3) {
        vertex(triangle.a, i);
        vertex(triangle.b, i + 1);
        vertex(triangle.c, i + 2);
        if (center && triangle.containsPoint(center)) return center;
        const size = triangle.getArea();
        if (size > area) {
          area = size;
          anchor = triangle.getMidpoint(new THREE.Vector3());
        }
      }
    }
    return anchor;
  }

  for (const load of overlay.loads ?? []) {
    let labelled = false;
    for (const face of load.faces ?? []) {
      if (!face.face_id) continue;
      const color = face.stale ? STALE_COLOR : LOAD_COLOR;

      const center = highlight(face, color);
      if (!center) continue;
      if (face.stale) {
        group.add(createStaleMarker(center, scaleHint));
      } else {
        // The label gives the size of the whole load, so only its first arrow carries it.
        group.add(createLoadArrow(center, load, transform, scaleHint, !labelled));
        labelled = true;
      }
    }
  }

  for (const constraint of overlay.constraints ?? []) {
    for (const face of constraint.faces ?? []) {
      if (!face.face_id) continue;
      const color = face.stale ? STALE_COLOR : CONSTRAINT_COLOR;

      const center = highlight(face, color);
      if (!center) continue;
      if (face.stale) {
        group.add(createStaleMarker(center, scaleHint));
      } else {
        group.add(createConstraintGlyph(center, face, transform, scaleHint));
      }
    }
  }

  return group;
}

export function disposeCaeSetupGroup(group: THREE.Group) {
  group.traverse((child) => {
    if (child instanceof THREE.Mesh) {
      disposeHighlightObject(child);
    } else if (child instanceof THREE.Sprite) {
      child.material.map?.dispose();
      child.material.dispose();
    } else if (child instanceof THREE.ArrowHelper) {
      child.dispose();
    }
  });
}
