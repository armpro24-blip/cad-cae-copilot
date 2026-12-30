import * as THREE from "three";

import type { FieldRegionsDocument, FieldRegionCluster } from "../../types";
import { modelToDisplayVec, type DisplayTransform } from "./coordinateFrames";
import { createLabelSprite } from "./labelSprite";

const STRESS_COLOR = 0xef4444;       // red-500
const DISPLACEMENT_COLOR = 0x3b82f6; // blue-500
const FALLBACK_COLOR = 0xfacc15;     // amber-300

function fieldNameToColorHint(field: string): number {
  const f = field.toLowerCase();
  if (f.includes("stress") || f.includes("von_mises") || f.includes("tresca")) return STRESS_COLOR;
  if (f.includes("displacement") || f.includes("disp")) return DISPLACEMENT_COLOR;
  return FALLBACK_COLOR;
}

function createClusterMarker(
  cluster: FieldRegionCluster,
  transform: DisplayTransform,
  scaleHint: number,
  maxMagnitude: number,
  field: string,
  isPeak: boolean,
): THREE.Object3D {
  const group = new THREE.Group();
  group.name = `cluster-${cluster.id}`;
  // Older documents hold only the centroid, which is not where the value occurs.
  const at = cluster.peak_location ?? cluster.location;
  const center = modelToDisplayVec(at.x, at.y, at.z, transform);

  const normalized = maxMagnitude > 0 ? cluster.magnitude.value / maxMagnitude : 0.5;
  const radius = scaleHint * (0.006 + normalized * 0.008);

  const color = fieldNameToColorHint(field);
  const sphere = new THREE.Mesh(
    new THREE.SphereGeometry(radius, 16, 16),
    new THREE.MeshBasicMaterial({
      color,
      transparent: true,
      opacity: 0.85,
      depthTest: false,
    }),
  );
  sphere.position.copy(center);
  sphere.renderOrder = 1100;
  group.add(sphere);

  // Small inner core for contrast.
  const core = new THREE.Mesh(
    new THREE.SphereGeometry(radius * 0.4, 12, 12),
    new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.9, depthTest: false }),
  );
  core.position.copy(center);
  core.renderOrder = 1101;
  group.add(core);

  // A value is only printed where it occurs; the model browser lists the others.
  if (cluster.peak_location) {
    const label = createLabelSprite(`${cluster.magnitude.value.toPrecision(3)} ${cluster.magnitude.unit}`);
    label.position.copy(center);
    label.userData.optional = !isPeak;
    group.add(label);
  }

  (group as THREE.Object3D & { userData: Record<string, unknown> }).userData = {
    type: "field-region-cluster",
    cluster,
  };

  return group;
}

function computeScaleHint(object: THREE.Object3D): number {
  const box = new THREE.Box3().setFromObject(object);
  const size = new THREE.Vector3().subVectors(box.max, box.min);
  const maxDim = Math.max(size.x, size.y, size.z);
  return Number.isFinite(maxDim) && maxDim > 0 ? maxDim : 1;
}

export function buildFieldRegionMarkerGroup(
  document: FieldRegionsDocument,
  object: THREE.Object3D,
  transform: DisplayTransform,
): THREE.Group {
  const group = new THREE.Group();
  group.name = "field-region-markers";
  const scaleHint = computeScaleHint(object);
  const maxMagnitude = Math.max(
    1e-12,
    ...document.clusters.map((c) => c.magnitude.value),
  );
  // The highest value is placed first, so that a lower one gives way to it.
  const highestFirst = [...document.clusters].sort((a, b) => b.magnitude.value - a.magnitude.value);
  highestFirst.forEach((cluster, index) => {
    group.add(createClusterMarker(cluster, transform, scaleHint, maxMagnitude, document.field, index === 0));
  });
  return group;
}

export function disposeFieldRegionMarkerGroup(group: THREE.Group): void {
  group.traverse((obj) => {
    if (obj instanceof THREE.Mesh) {
      obj.geometry.dispose();
      const material = obj.material;
      if (Array.isArray(material)) material.forEach((m) => m.dispose());
      else material.dispose();
    } else if (obj instanceof THREE.Sprite) {
      obj.material.map?.dispose();
      obj.material.dispose();
    }
  });
}
