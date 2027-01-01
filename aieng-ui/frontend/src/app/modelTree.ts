import type { BrepFaceEntity, BrepGraphSnapshot, PickedFace } from "../appTypes";
import type { CaeSetupOverlayConstraint, CaeSetupOverlayFace, CaeSetupOverlayLoad, CaeSetupOverlayResponse, FieldRegionsDocument, ProjectSummary } from "../types";

const AXES = ["X", "Y", "Z"];

/** "−Z" for an axis-aligned vector, otherwise its components. */
export function directionLabel(vector: number[] | null | undefined): string | null {
  if (!vector || vector.length !== 3) return null;
  const length = Math.hypot(...vector);
  if (!length) return null;
  const unit = vector.map((value) => value / length);
  const axis = unit.findIndex((value) => Math.abs(value) > 0.999);
  if (axis >= 0) return `${unit[axis] < 0 ? "−" : "+"}${AXES[axis]}`;
  return `[${unit.map((value) => value.toFixed(2)).join(", ")}]`;
}

const quantity = (value: number) => value.toLocaleString("en-US", { maximumFractionDigits: 1 });

/** What an engineer would call the face; its id stays in the pointer. */
function faceLabel(face: BrepFaceEntity, normal: string | null): string {
  switch (face.surface_type) {
    case "plane": return normal && !normal.startsWith("[") ? `Plane ${normal}` : "Plane";
    case "cylinder": return face.radius_mm ? `Cylinder Ø${quantity(face.radius_mm * 2)}` : "Cylinder";
    case "cone": return "Cone";
    case "torus": return "Torus";
    case "sphere": return "Sphere";
    case "bspline": case "bezier": case "freeform": case "surface_of_revolution": case "surface_of_extrusion": return "Curved face";
    default: return face.id;
  }
}

export function faceItem(face: BrepFaceEntity): PickedFace {
  const normal = face.surface_type === "plane" ? directionLabel(face.normal) : null;
  return {
    pointer: face.pointer ?? `@face:${face.id}`,
    label: faceLabel(face, normal),
    surface_type: face.surface_type ?? "unknown",
    roles: face.roles ?? [],
    brief: face.area_mm2 ? `${quantity(face.area_mm2)} mm²` : undefined,
    detail: [
      face.surface_type,
      face.radius_mm ? `R${quantity(face.radius_mm)} mm` : null,
      face.area_mm2 ? `${quantity(face.area_mm2)} mm²` : null,
      normal ? `faces ${normal}` : null,
    ].filter(Boolean).join(" · "),
  };
}

export type PartNode = { item: PickedFace; faces: PickedFace[] };

/**
 * Solids with their faces. A solid takes the name of the group holding exactly its faces,
 * except a "hollow body": that is a guess from the solid's fill ratio, and an L-bracket fits it.
 */
export function partNodes(brep: BrepGraphSnapshot | null): PartNode[] {
  if (!brep) return [];
  const bodies = new Map<string, BrepFaceEntity[]>();
  for (const face of Object.values(brep.faces)) {
    if (!face.body_id) continue;
    bodies.set(face.body_id, [...(bodies.get(face.body_id) ?? []), face]);
  }
  return [...bodies].sort(([a], [b]) => a.localeCompare(b)).map(([bodyId, faces]) => {
    const ids = faces.map((face) => face.id);
    const group = Object.values(brep.groups).find(
      (item) => item.feature_type !== "hollow_body" && item.members.length === ids.length && ids.every((id) => item.members.includes(id)),
    );
    return {
      item: {
        kind: "part",
        pointer: group ? `@group:${group.id}` : bodyId,
        label: group?.label ?? bodyId,
        surface_type: "solid",
        roles: [],
        faceIds: ids,
        brief: `${ids.length} faces`,
        detail: `${ids.length} faces`,
      },
      faces: [...faces].sort((a, b) => (b.area_mm2 ?? 0) - (a.area_mm2 ?? 0) || a.id.localeCompare(b.id)).map(faceItem),
    };
  });
}

const STANDARD_GRAVITY_MM_S2 = 9806.65;

/** Size and kind of a stored load, e.g. "500 N" or "torque 25 N·m". */
function loadLabel(load: object): string {
  const values = load as Record<string, unknown>;
  const size = (key: string, unit: string, scale = 1) =>
    typeof values[key] === "number" ? `${Number(((values[key] as number) / scale).toPrecision(4))} ${unit}` : null;
  const type = String(values.type ?? "load").replace("_", " ");
  const special = {
    torque: size("torque_n_m", "N·m"),
    pressure: size("pressure_mpa", "MPa"),
    gravity: size("acceleration_mm_s2", "g", STANDARD_GRAVITY_MM_S2),
    "remote force": size("total_force_n", "N"),
    "point force": size("total_force_n", "N"),
    bearing: size("total_force_n", "N"),
    mass: size("mass_kg", "kg"),
    heat: size("power_w", "W"),
    convection: [size("film_w_m2k", "W/(m²·K)"), size("ambient_c", "°C")].filter(Boolean).join(", ") || null,
  }[type];
  return special ? `${type} ${special}` : (typeof values.value_n === "number" ? `${quantity(values.value_n)} N` : type);
}

/** Named by what they do; the id stays in the detail, where the agent task needs it. */
export function setupItems(setup: CaeSetupOverlayResponse | null): PickedFace[] {
  type Entry = CaeSetupOverlayLoad | CaeSetupOverlayConstraint;
  const target = (entry: Entry) => entry.selector || entry.target_feature;
  const where = (entry: Entry) => [
    target(entry),
    entry.faces?.some((face) => face.stale) ? "face changed" : entry.face_ids?.length ? entry.face_ids.join(", ") : "face not resolved",
    entry.id,
  ].filter(Boolean).join(" · ");
  const brief = (entry: Entry) => [
    entry.faces?.some((face) => face.stale) ? "face changed" : entry.face_ids?.length ? null : "face not resolved",
    target(entry),
  ].filter(Boolean).join(", ") || undefined;
  const loads = (setup?.loads ?? []).map((load, index): PickedFace => {
    const whole = load.type === "gravity" || load.target_feature === "EALL";
    return {
      kind: "load",
      pointer: load.id ?? `load ${index + 1}`,
      label: [load.label ?? loadLabel(load), directionLabel(load.direction)].filter(Boolean).join(" "),
      surface_type: load.type ?? "load",
      roles: [],
      faceIds: load.face_ids ?? [],
      brief: whole ? "whole part" : brief(load),
      detail: whole ? ["whole part", load.id].filter(Boolean).join(" · ") : where(load),
    };
  });
  const supports = (setup?.constraints ?? []).map((support, index): PickedFace => ({
    kind: "support",
    pointer: support.id ?? `support ${index + 1}`,
    label: support.type ?? "support",
    surface_type: support.type ?? "support",
    roles: [],
    faceIds: support.face_ids ?? [],
    brief: brief(support),
    detail: where(support),
  }));
  // "Fix the bolt holes" is stored as one support per hole but was said, and is read, as one.
  const groups = new Map<string, PickedFace[]>();
  supports.forEach((item, index) => {
    const selector = setup!.constraints![index].selector;
    const key = selector ? `${item.label}|${selector}|${item.brief}` : item.pointer;
    groups.set(key, [...(groups.get(key) ?? []), item]);
  });
  const merged = [...groups.values()].map((items) => items.length === 1 ? items[0] : {
    ...items[0],
    pointer: items.map((item) => item.pointer).join(", "),
    label: `${items[0].label} (${items.length})`,
    faceIds: items.flatMap((item) => item.faceIds ?? []),
    detail: items.map((item) => item.detail).join("; "),
  });
  return [...loads, ...merged];
}

export function hotspotItems(regions: FieldRegionsDocument | null, brep: BrepGraphSnapshot | null): PickedFace[] {
  return (regions?.clusters ?? []).map((cluster) => {
    const at = cluster.peak_location ?? cluster.location;
    const near = [
      cluster.feature_ref ? brep?.groups[cluster.feature_ref]?.label ?? cluster.feature_ref : null,
      cluster.cae_target_ref,
    ].filter(Boolean).join(", ");
    return {
      kind: "hotspot",
      pointer: cluster.id,
      label: `${cluster.magnitude.value.toPrecision(3)} ${cluster.magnitude.unit}`,
      surface_type: regions!.field,
      roles: [],
      faceIds: [],
      point: [at.x, at.y, at.z],
      brief: cluster.feature_ref ? `near ${brep?.groups[cluster.feature_ref]?.label ?? cluster.feature_ref}` : undefined,
      detail: [
        near ? `near ${near}` : null,
        // Older documents hold only the centroid, which can lie away from the peak.
        `${regions!.field} ${cluster.peak_location ? "peak" : "region centre"} at (${[at.x, at.y, at.z].map((value) => value.toFixed(1)).join(", ")}) mm`,
      ].filter(Boolean).join(" · "),
    } satisfies PickedFace;
  });
}

type Row = Record<string, unknown>;

/**
 * Loads and supports for projects whose setup came from `cae.setup_static`.
 * The setup-overlay endpoint only reads `simulation/setup.yaml` and answers
 * "no_setup" for them, although the package names every bound face.
 */
export function setupFromSummary(
  cae: ProjectSummary["cae"] | null | undefined,
  brep: BrepGraphSnapshot | null,
): CaeSetupOverlayResponse | null {
  const mappings = (cae?.mapping?.mappings as Row[] | undefined) ?? [];
  const facesOf = (entry: Row): { face_ids: string[]; faces: CaeSetupOverlayFace[] } => {
    const mapped = mappings.find((item) => {
      const target = (item.maps_to as Row | undefined)?.cae_target_id;
      return (entry.id !== undefined && target === entry.id) || (entry.target !== undefined && item.cae_entity === entry.target);
    });
    const pointer = typeof entry.target === "string" && entry.target.startsWith("@face:") ? [entry.target.slice(6)] : [];
    const face_ids = (mapped?.face_ids as string[] | undefined) ?? pointer;
    return {
      face_ids,
      faces: face_ids.map((id) => {
        const face = brep?.faces[id];
        return {
          face_id: id, center_mm: entry.type === "point_force" ? (entry.point_mm as number[]) : face?.center, normal: face?.normal,
          bounding_box_mm: face?.bounding_box, surface_type: face?.surface_type, stale: !face,
        };
      }),
    };
  };
  const allFacesOf = (entries: Row[]) => {
    const each = entries.map(facesOf);
    return { face_ids: each.flatMap((entry) => entry.face_ids), faces: each.flatMap((entry) => entry.faces) };
  };
  // A torque, remote force or bearing load on several faces is stored once per face, each with its whole size.
  const wholeSize = (load: Row) => load.load_group && ["torque", "remote_force", "point_force", "bearing", "heat", "convection"].includes(String(load.type));
  const rows = (cae?.loads ?? []) as Row[];
  const loads = rows.filter((load) => !wholeSize(load) || rows.find((other) => other.load_group === load.load_group) === load).map((load) => ({
    id: load.id as string,
    selector: load.target_selector as string | undefined,
    target_feature: load.target === "EALL" ? "EALL" : undefined,
    type: load.type as string,
    value_n: load.value_n as number | undefined,
    magnitude_n: load.value_n as number | undefined,
    label: loadLabel(load),
    direction: load.direction as number[] | undefined,
    ...(wholeSize(load) ? allFacesOf(rows.filter((other) => other.load_group === load.load_group)) : facesOf(load)),
  }));
  const constraints = (cae?.boundary_conditions ?? []).map((support) => ({
    id: support.id as string,
    type: support.type as string,
    selector: support.target_selector as string | undefined,
    ...facesOf(support),
  }));
  if (!brep || (!loads.length && !constraints.length)) return null;
  return { available: true, setup_source: "simulation/cae_imports", loads, constraints };
}
