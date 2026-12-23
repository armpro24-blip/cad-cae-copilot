import { unzipSync } from "three/examples/jsm/libs/fflate.module.js";

import { api } from "../api";

export type RunGeometry = {
  /** Where the geometry was read from, for display. */
  source: string;
  volumes: Array<{ name: string; mm3: number }>;
  /** Overall size in mm. */
  size: [number, number, number] | null;
  /** Preview asset, for the outline in the viewer. */
  glb: ArrayBuffer | null;
};

type Topology = { entities?: Array<{ type?: string; id?: string; name?: string; volume?: number; bounding_box?: number[] }> };

export function readTopology(topology: Topology | null | undefined): Pick<RunGeometry, "volumes" | "size"> {
  const solids = (topology?.entities ?? []).filter((entity) => entity.type === "solid");
  const boxes = solids.map((solid) => solid.bounding_box).filter((box): box is number[] => box?.length === 6);
  const span = (axis: number) =>
    Math.max(...boxes.map((box) => box[axis + 3])) - Math.min(...boxes.map((box) => box[axis]));
  return {
    volumes: solids
      .filter((solid) => typeof solid.volume === "number")
      .map((solid) => ({ name: solid.name ?? solid.id ?? "solid", mm3: solid.volume! })),
    size: boxes.length ? [span(0), span(1), span(2)] : null,
  };
}

const revisionOf = (status: unknown) =>
  (status as { current_geometry_revision?: number } | null)?.current_geometry_revision;

/**
 * Geometry a run was solved on: the package itself when it is still at that
 * revision, otherwise the CAD snapshot that recorded the same revision. No
 * match returns null; a neighbouring snapshot is never substituted.
 */
export async function loadRunGeometry(
  projectId: string, revision: number | null, signal: AbortSignal,
): Promise<RunGeometry | null> {
  if (revision === null) return null;
  const status = await api.getProjectArtifact(projectId, "state/revalidation_status.json", signal);
  if (revisionOf(status.parsed_json) === revision) {
    const topology = await api.getProjectArtifact(projectId, "geometry/topology_map.json", signal);
    return { source: "current model", glb: null, ...readTopology(topology.parsed_json as Topology) };
  }

  const base = `${api.base}/assets/projects/${projectId}/snapshots`;
  // The manifest grows with every edit; a cached copy would hide the newest snapshot.
  const manifest = await fetch(`${base}/manifest.jsonl`, { signal, cache: "no-cache" });
  if (manifest.status === 404) return null;
  if (!manifest.ok) throw new Error(`Snapshot list: HTTP ${manifest.status}`);
  const ids = (await manifest.text()).split("\n").filter(Boolean)
    .map((line) => (JSON.parse(line) as { snapshot_id: string }).snapshot_id);
  const members = ["state/revalidation_status.json", "geometry/topology_map.json", "geometry/preview.glb"];
  for (const id of ids.reverse()) {
    const response = await fetch(`${base}/${id}.aieng`, { signal });
    if (response.status === 404) continue; // Pruned since the list was written.
    if (!response.ok) throw new Error(`Snapshot ${id}: HTTP ${response.status}`);
    const files = unzipSync(new Uint8Array(await response.arrayBuffer()), { filter: (file) => members.includes(file.name) });
    const json = (name: string) => files[name] ? JSON.parse(new TextDecoder().decode(files[name])) : null;
    if (revisionOf(json(members[0])) !== revision) continue;
    const glb = files[members[2]];
    return {
      source: `snapshot ${id}`,
      // slice() copies: the unzipped view may share a larger buffer.
      glb: glb ? (glb.slice().buffer as ArrayBuffer) : null,
      ...readTopology(json(members[1])),
    };
  }
  return null;
}
