import * as THREE from "three";

import type { BrepGraphSnapshot, PickedFace } from "../../appTypes";
import { displayToModelPoint, type DisplayTransform } from "./coordinateFrames";

/** Extent and area of a face or a mesh piece, in model millimetres. */
type Shape = { box: number[]; area: number | null };
type Face = Shape & { id: string };
type Piece = Shape & { node: THREE.Mesh };

// Squared distance between extents plus area difference, both in mm². Centres alone
// confuse concentric and mirrored faces.
function mismatch(a: Shape, b: Shape): number {
  let sum = a.area !== null && b.area !== null ? Math.abs(a.area - b.area) : 0;
  for (let i = 0; i < 6; i++) sum += (a.box[i] - b.box[i]) ** 2;
  return sum;
}

function union(shapes: Shape[]): Shape {
  const at = (i: number) => shapes.map((shape) => shape.box[i]).reduce((a, b) => (i < 3 ? Math.min(a, b) : Math.max(a, b)));
  return { box: [0, 1, 2, 3, 4, 5].map(at), area: null };
}

function measure(node: THREE.Mesh, transform: DisplayTransform): Shape {
  const { index, attributes: { position } } = node.geometry as THREE.BufferGeometry;
  const points = Array.from({ length: position.count }, (_, i) =>
    displayToModelPoint(new THREE.Vector3().fromBufferAttribute(position, i).applyMatrix4(node.matrixWorld), transform));
  const box = new THREE.Box3().setFromPoints(points);
  const triangle = new THREE.Triangle();
  const count = index ? index.count : position.count;
  let area = 0;
  for (let i = 0; i + 2 < count; i += 3) {
    const [a, b, c] = [i, i + 1, i + 2].map((k) => points[index ? index.getX(k) : k]);
    area += triangle.set(a, b, c).getArea();
  }
  return { box: [...box.min.toArray(), ...box.max.toArray()], area };
}

/** Pair pieces with candidates one to one: each round, a contested candidate goes to its closest piece. */
function pairUp<P extends Shape, C extends Shape>(pieces: P[], candidates: C[], pair: (piece: P, candidate: C) => void) {
  const free = new Set(candidates);
  let open = pieces;
  while (open.length && free.size) {
    const claims = new Map<C, { piece: P; cost: number }>();
    for (const piece of open) {
      let best: C | null = null;
      let cost = Infinity;
      for (const candidate of free) {
        const value = mismatch(piece, candidate);
        if (value < cost) { cost = value; best = candidate; }
      }
      if (!best) return;
      const claim = claims.get(best);
      if (!claim || cost < claim.cost) claims.set(best, { piece, cost });
    }
    const placed = new Set<P>();
    for (const [candidate, { piece }] of claims) {
      pair(piece, candidate);
      placed.add(piece);
      free.delete(candidate);
    }
    open = open.filter((piece) => !placed.has(piece));
  }
}

/**
 * Which displayed mesh piece is which B-Rep face. A GLB holds one primitive per face and
 * one node per solid, but not in the order of the topology map, so they are matched by shape:
 * solids first (touching solids can share an identical face), then the faces of each solid.
 * Returns null when the mesh is not split by face, as in projects imported before previews were.
 */
export function buildFaceIdentityMaps(
  object: THREE.Object3D,
  snapshot: BrepGraphSnapshot,
  transform: DisplayTransform,
): { primitiveToFace: Map<THREE.Object3D, PickedFace>; faceToPrimitives: Map<string, THREE.Mesh[]> } | null {
  const facesByBody = new Map<string, Face[]>();
  for (const [id, face] of Object.entries(snapshot.faces)) {
    const center = face.center?.length === 3 ? face.center : null;
    const box = face.bounding_box?.length === 6 ? face.bounding_box : center && [...center, ...center];
    if (!box) continue;
    const body = face.body_id ?? "";
    facesByBody.set(body, [...(facesByBody.get(body) ?? []), { id, box, area: face.area_mm2 ?? null }]);
  }
  const faces = [...facesByBody.values()].flat();

  // GLTFLoader puts the primitives of one solid under one parent.
  const piecesBySolid = new Map<THREE.Object3D, Piece[]>();
  object.updateMatrixWorld(true);
  object.traverse((node) => {
    if (!(node instanceof THREE.Mesh) || !node.geometry.attributes.position?.count) return;
    const solid = node.parent ?? node;
    piecesBySolid.set(solid, [...(piecesBySolid.get(solid) ?? []), { node, ...measure(node, transform) }]);
  });
  const pieces = [...piecesBySolid.values()].flat();
  // Fewer pieces than faces: the mesh is merged, so a piece does not say which face was hit. The hit point does.
  if (!faces.length || pieces.length < faces.length) return null;

  const primitiveToFace = new Map<THREE.Object3D, PickedFace>();
  const faceToPrimitives = new Map<string, THREE.Mesh[]>();
  const bind = ({ node }: Piece, { id }: Face) => {
    const face = snapshot.faces[id];
    const pointer = face.pointer ?? `@face:${id}`;
    primitiveToFace.set(node, { pointer, label: pointer, surface_type: face.surface_type || "unknown", roles: face.roles ?? [] });
    faceToPrimitives.set(id, [...(faceToPrimitives.get(id) ?? []), node]);
  };

  const solids = [...piecesBySolid.values()].map((items) => ({ items, ...union(items) }));
  const bodies = [...facesByBody.values()].map((items) => ({ items, ...union(items) }));
  const left = new Set(solids);
  for (const count of new Set(bodies.map((body) => body.items.length))) {
    const sameCount = (group: { items: unknown[] }) => group.items.length === count;
    pairUp(solids.filter(sameCount), bodies.filter(sameCount), (solid, body) => {
      left.delete(solid);
      pairUp(solid.items, body.items, bind);
    });
  }
  // Older packages without solids, or a solid whose faces were merged: the closest face, however often.
  for (const solid of left) {
    for (const piece of solid.items) pairUp([piece], faces, bind);
  }
  return { primitiveToFace, faceToPrimitives };
}
