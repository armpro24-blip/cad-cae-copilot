import { expect, it, vi } from "vitest";

import { loadProjectSummary } from "./loadProjectSummary";

const FULL = { project: { id: "p1" }, members: ["full"] };
const missing = { exists: false, parsed_json: null, text: null };
const found = (parsed_json: object) => ({ exists: true, parsed_json, text: JSON.stringify(parsed_json) });

function backend(overrides: Record<string, unknown> = {}) {
  const answers: Record<string, unknown> = {
    summary: { status: { has_results: true } },
    "/api/projects": [{ id: "p1", name: "Plate" }],
    "manifest.json": found({ model_id: "p1" }),
    "simulation/cae_imports/parsed_materials.json": found({ materials: [{ name: "Al" }] }),
    "simulation/cae_imports/parsed_boundary_conditions.json": found({ boundary_conditions: [{ id: "bc_001" }] }),
    "simulation/cae_imports/parsed_loads.json": found({ loads: [{ id: "load_001" }] }),
    "simulation/cae_mapping.json": found({ mappings: [] }),
    ...overrides,
  };
  return vi.fn(async (path: string) => {
    if (path === "/api/projects/p1") return FULL;
    const key = path.endsWith("/cae-result-summary") ? "summary"
      : path.includes("/artifact?path=") ? decodeURIComponent(path.split("path=")[1]) : path;
    const answer = answers[key] ?? missing;
    if (answer instanceof Error) throw answer;
    return answer;
  }) as unknown as Parameters<typeof loadProjectSummary>[1] & ReturnType<typeof vi.fn>;
}

it("opens a solved project without the slow full summary", async () => {
  const get = backend();
  const summary = await loadProjectSummary("p1", get);
  expect(summary).toMatchObject({
    project: { name: "Plate" },
    cae: { results_available: true, materials: [{ name: "Al" }], loads: [{ id: "load_001" }], boundary_conditions: [{ id: "bc_001" }] },
  });
  expect(get).not.toHaveBeenCalledWith("/api/projects/p1");
});

it.each<[string, Record<string, unknown>]>([
  ["there are no results", { summary: { status: { has_results: false } } }],
  ["a saved review needs its fingerprint check", { "results/design_review.json": found({}) }],
  ["design restrictions need the feature graph", { "ai/protected_regions.json": found({}) }],
  ["the setup is kept elsewhere", { "simulation/cae_imports/parsed_materials.json": missing }],
  ["a request fails", { "manifest.json": new Error("offline") }],
])("uses the full summary when %s", async (_reason, overrides) => {
  expect(await loadProjectSummary("p1", backend(overrides))).toBe(FULL);
});
