import type { ArtifactResponse, ProjectRecord, ProjectSummary } from "./types";

type Get = <T>(path: string) => Promise<T>;
type Cae = NonNullable<ProjectSummary["cae"]>;
type Rows = Array<Record<string, unknown>>;

/**
 * Load a project summary without waiting on the solver-result parse.
 *
 * For a solved project `GET /api/projects/{id}` re-parses the full FRD once per
 * selectable field (measured: 23 s on an 84k-node result). Every fact the
 * workbench shows is also served by endpoints that answer in milliseconds, so
 * solved projects are composed from those. Anything the fast path does not
 * cover (no results yet, a saved design review, a failed request) goes to the
 * full endpoint, which stays the authority.
 */
export async function loadProjectSummary(projectId: string, get: Get): Promise<ProjectSummary> {
  return (await fastSummary(projectId, get).catch(() => null)) ?? get<ProjectSummary>(`/api/projects/${projectId}`);
}

async function fastSummary(projectId: string, get: Get): Promise<ProjectSummary | null> {
  const results = await get<NonNullable<Cae["result_summary"]>>(`/api/projects/${projectId}/cae-result-summary`);
  if (!results?.status?.has_results) return null;

  const artifact = (path: string) =>
    get<ArtifactResponse>(`/api/projects/${projectId}/artifact?path=${encodeURIComponent(path)}`);
  const [projects, manifest, review, regions, materials, supports, loads, mapping] = await Promise.all([
    get<ProjectRecord[]>("/api/projects"),
    artifact("manifest.json"),
    artifact("results/design_review.json"),
    artifact("ai/protected_regions.json"),
    artifact("simulation/cae_imports/parsed_materials.json"),
    artifact("simulation/cae_imports/parsed_boundary_conditions.json"),
    artifact("simulation/cae_imports/parsed_loads.json"),
    artifact("simulation/cae_mapping.json"),
  ]);
  const project = projects.find((item) => item.id === projectId);
  // A saved review is fingerprint-checked by the full endpoint only.
  if (!project || !manifest.exists || review.exists || manifest.text?.includes("design_review")) return null;
  // Only the full summary pairs validated declarations with the feature graph.
  if (regions.exists) return null;
  // A setup kept elsewhere (simulation/setup.yaml) is normalised by the full endpoint.
  if (!materials.exists || !supports.exists) return null;

  // Unpublished imports need actual ZIP membership for the read-only CAD preview.
  const members = project.status === "converted" && !project.web_asset
    ? (await get<{ artifacts: { path: string }[] }>(`/api/projects/${projectId}/artifact-manifest`))
        .artifacts.map(entry => entry.path)
    : [];

  const rows = (response: ArtifactResponse, key: string): Rows => {
    const value = (response.parsed_json as Record<string, unknown> | null)?.[key];
    return Array.isArray(value) ? (value as Rows) : [];
  };
  // Only what was read: the evidence index and counts stay absent, not zero.
  const cae = {
    present: true,
    results_available: true,
    materials: rows(materials, "materials"),
    boundary_conditions: rows(supports, "boundary_conditions"),
    loads: rows(loads, "loads"),
    mapping: mapping.parsed_json,
    result_summary: results,
  } as unknown as Cae;
  return { project, members, manifest: manifest.parsed_json as Record<string, unknown>, summary_mode: "composed", cae };
}
