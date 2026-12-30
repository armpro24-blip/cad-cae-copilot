/** @vitest-environment happy-dom */
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { strToU8, zipSync } from "three/examples/jsm/libs/fflate.module.js";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "../../api";
import type { RunComparison } from "../../types";
import { ComparePanel } from "./ComparePanel";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const topology = (height: number) => ({ entities: [
  { type: "solid", name: "plate", volume: 100 * 50 * height, bounding_box: [0, 0, 0, 100, 50, height] },
] });
const snapshot = (revision: number, height: number) => zipSync({
  "state/revalidation_status.json": strToU8(JSON.stringify({ current_geometry_revision: revision })),
  "geometry/topology_map.json": strToU8(JSON.stringify(topology(height))),
  "geometry/preview.glb": strToU8("glb"),
});

/** run_001 on revision 0 (8 mm), run_002 on revision 2 (12 mm, the current model). */
function backend(snapshotRevision: number, comparison: Partial<RunComparison> = {}) {
  vi.spyOn(api, "compareRuns").mockResolvedValue({
    status: "ok", geometry_changed: true, warnings: [],
    baseline: { run_id: "run_001", geometry_revision: 0 }, current: { run_id: "run_002", geometry_revision: 2 },
    comparison: [{ metric: "max_von_mises_stress", unit: "MPa", before: 20, after: 10, load_case_id: null }],
    ...comparison,
  } as unknown as RunComparison);
  const artifacts: Record<string, object> = {
    "state/revalidation_status.json": { current_geometry_revision: 2 },
    "geometry/topology_map.json": topology(12),
    "simulation/mesh/mesh_metadata.json": { geometry_revision: 2, element_count: 5000 },
    "simulation/runs/run_002/solver_run.json": { duration_seconds: 34.6 },
  };
  vi.spyOn(api, "getProjectArtifact").mockImplementation(async (_id, path) =>
    ({ exists: path in artifacts, parsed_json: artifacts[path] ?? null }) as never);
  vi.stubGlobal("fetch", vi.fn(async (url: string) => url.endsWith("manifest.jsonl")
    ? new Response('{"snapshot_id":"snap_1"}\n')
    : new Response(snapshot(snapshotRevision, 8) as BlobPart as Blob)));
}

const show = (props: Partial<React.ComponentProps<typeof ComparePanel>> = {}) => render(
  <ComparePanel
    projectId="p1" runs={["run_001", "run_002"]} version="v1" materials={[{ density: 2.7e-9 }]}
    outlineShown={false} onOutline={vi.fn()} {...props}
  />,
);
const row = (view: ReturnType<typeof render>, name: RegExp) =>
  [...view.getByRole("rowheader", { name }).closest("tr")!.querySelectorAll("td")].map((cell) => cell.textContent);

it("compares geometry, mass, stress and cost, and says what was not recorded", async () => {
  backend(0);
  const onOutline = vi.fn();
  const view = show({ onOutline });
  await view.findByRole("table");
  expect(row(view, /^Size/)).toEqual(["100×50×8", "100×50×12", ""]);
  // 40,000 mm³ and 60,000 mm³ of 2.7 g/cm³
  expect(row(view, /^Mass/)).toEqual(["108", "162", "+50.0%"]);
  expect(row(view, /von Mises/)).toEqual(["20", "10", "−50.0%"]);
  expect(row(view, /^Solve time/)).toEqual(["not recorded", "34.6", ""]);
  expect(row(view, /^Elements/)).toEqual(["not recorded", "5000", ""]);
  fireEvent.click(view.getByRole("button", { name: /Outline the earlier shape/ }));
  expect(onOutline).toHaveBeenLastCalledWith(expect.any(ArrayBuffer));
});

it("does not substitute a snapshot of another revision", async () => {
  backend(1);
  const view = show();
  await view.findByRole("table");
  expect(row(view, /^Volume/)).toEqual(["not recorded", "60,000", ""]);
  expect((view.getByRole("button", { name: /Outline/ }) as HTMLButtonElement).disabled).toBe(true);
});

it("does not pass a failed read off as missing data", async () => {
  backend(0);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 500 })));
  const view = show();
  await view.findByRole("table");
  expect(view.getByRole("alert").textContent).toContain("HTTP 500");
  expect(row(view, /^Volume/)).toEqual(["not read", "60,000", ""]);
});

it("gives no mass without exactly one material density", async () => {
  backend(0);
  const view = show({ materials: [{ density: 2.7e-9 }, { density: 7.8e-9 }] });
  await view.findByRole("table");
  expect(row(view, /^Mass/)).toEqual(["not recorded", "not recorded", ""]);
});

it("warns when both runs solved the same geometry", async () => {
  backend(0, { geometry_changed: false });
  expect(await show().findByText(/not a before and after/)).toBeTruthy();
});

it("folds away what is true of every before and after, and keeps real warnings in view", async () => {
  backend(0, { warnings: ["run_001: revision 0 predates active revision 1.", "The applied resultant force vectors differ between runs."] });
  const view = show();
  expect((await view.findByText(/force vectors differ/)).className).toContain("is-warn");
  expect(view.getByText(/predates active/).closest("details")).toBeTruthy();
});

it("reports a refused comparison and never compares a single run", async () => {
  backend(0, { status: "error", message: "run_001 has no result" });
  const view = show();
  await waitFor(() => expect(view.getByRole("alert").textContent).toBe("run_001 has no result"));
  cleanup();
  vi.mocked(api.compareRuns).mockClear();
  expect(show({ runs: ["run_001"] }).getByText(/One solved run so far/)).toBeTruthy();
  expect(api.compareRuns).not.toHaveBeenCalled();
});

it("opens on the last design change, not on a mesh refinement of the same shape", async () => {
  const revisions = { run_001: 0, run_002: 1, run_003: 1 } as Record<string, number | undefined>;
  const opensOn = async () => {
    backend(0);
    vi.mocked(api.getProjectArtifact).mockImplementation(async (_id, path) => {
      const run = /runs\/(run_\d+)\/deck_provenance/.exec(path)?.[1];
      return { exists: Boolean(run), parsed_json: run ? { geometry_revision: revisions[run] } : null } as never;
    });
    const view = show({ runs: ["run_001", "run_002", "run_003"] });
    await view.findByRole("table");
    const pair = vi.mocked(api.compareRuns).mock.calls.map((call) => [call[1], call[2]]);
    cleanup();
    vi.restoreAllMocks();
    return pair;
  };
  expect(await opensOn()).toEqual([["run_001", "run_003"]]);
  // Nothing says the shapes differ, so the previous run stays the default.
  revisions.run_001 = undefined;
  expect(await opensOn()).toEqual([["run_002", "run_003"]]);
});
