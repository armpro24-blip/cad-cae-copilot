import type { BrepGraphSnapshot } from "../appTypes";
import type { ChangeRecord } from "../types";

/** Focus verified bore walls only when the remaining changes are planes on those bodies. */
export function diameterFocus(change?: ChangeRecord, graph?: BrepGraphSnapshot | null): string[] | null {
  const changed = change?.changed_face_ids;
  if (!graph || !changed?.length || !change?.facts?.length ||
      change.certainty === "unknown" || change.unexpected_parts?.length) return null;

  const walls = new Set<string>();
  const bodies = new Set<string>();
  for (const fact of change.facts) {
    if (fact.kind !== "diameter" || !fact.face_ids?.length || fact.count !== fact.face_ids.length ||
        fact.unit !== "mm" || typeof fact.after !== "number" || !(fact.after > 0) ||
        typeof fact.before !== "number" || !(fact.before > 0) || fact.before === fact.after) return null;
    for (const id of fact.face_ids) {
      const face = graph.faces[id];
      if (!changed.includes(id) || walls.has(id) || face?.surface_type !== "cylinder" ||
          !face.body_id || face.radius_mm !== fact.after / 2) return null;
      walls.add(id);
      bodies.add(face.body_id);
    }
  }
  for (const id of changed) {
    if (walls.has(id)) continue;
    const face = graph.faces[id];
    if (face?.surface_type !== "plane" || !face.body_id || !bodies.has(face.body_id)) return null;
  }
  return walls.size < changed.length ? [...walls] : null;
}
