import * as THREE from "three";
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js";

/** Finding the edges of a larger model would delay its first picture. */
const MAX_TRIANGLES = 400_000;
const SHARP_DEGREES = 25;

/**
 * Draw the sharp edges of a loaded model as thin lines, so its shape reads in any colour.
 *
 * A preview holds one mesh per CAD face. The faces of a part are joined first: otherwise every
 * seam between two tangent faces would be drawn as well.
 */
export function addCadEdges(object: THREE.Object3D): void {
  const parts = new Map<THREE.Object3D, THREE.Mesh[]>();
  let triangles = 0;
  object.updateMatrixWorld(true);
  object.traverse((node) => {
    if (!(node instanceof THREE.Mesh) || !node.geometry.attributes.position) return;
    triangles += (node.geometry.index ?? node.geometry.attributes.position).count / 3;
    const part = node.parent ?? node;
    parts.set(part, [...(parts.get(part) ?? []), node]);
  });
  const size = new THREE.Box3().setFromObject(object).getSize(new THREE.Vector3()).length();
  if (!size || triangles > MAX_TRIANGLES) return;

  const material = new THREE.LineBasicMaterial({ color: 0x0c0f13, transparent: true, opacity: 0.6 });
  const toObject = object.matrixWorld.clone().invert();
  // EdgesGeometry joins points closer than 1e-4, so give every model the same size first.
  const scale = 10 / size;
  for (const meshes of parts.values()) {
    const faces = meshes.map((mesh) => {
      const face = new THREE.BufferGeometry();
      face.setAttribute("position", mesh.geometry.attributes.position.clone());
      face.setIndex(mesh.geometry.index);
      const flat = face.index ? face.toNonIndexed() : face;
      return flat.applyMatrix4(toObject.clone().multiply(mesh.matrixWorld)).scale(scale, scale, scale);
    });
    const joined = mergeGeometries(faces);
    if (!joined) continue;
    const lines = new THREE.LineSegments(new THREE.EdgesGeometry(joined, SHARP_DEGREES), material);
    joined.dispose();
    lines.name = "cad-edges";
    lines.scale.setScalar(1 / scale);
    lines.raycast = () => undefined; // Clicks belong to the face behind the line.
    object.add(lines);
    // Push the faces back a little, so that the lines on them are not half hidden.
    for (const mesh of meshes) {
      for (const each of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
        Object.assign(each, { polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
      }
    }
  }
}
