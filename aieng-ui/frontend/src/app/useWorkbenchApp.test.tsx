/** @vitest-environment happy-dom */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "../api";
import type { ProjectRecord, ProjectSummary, SolverFieldDescriptor } from "../types";
import { useWorkbenchApp } from "./useWorkbenchApp";

// Settings are outside this test's scope; do not hydrate credentials/storage.
vi.mock("./useRuntimeSettings", () => ({ useRuntimeSettings: () => ({
  applyRuntimeSnapshot: vi.fn(), runtime: null, runtimeNotice: null,
}) }));
vi.mock("../api", async (original) => {
  const actual = await original<typeof import("../api")>();
  return { api: { ...actual.api, runtime: vi.fn(async () => ({})),
    listProjects: vi.fn(), getProject: vi.fn(), getFieldDescriptor: vi.fn(),
  } };
});

class FakeEventSource {
  static current: FakeEventSource;
  onmessage: ((event: { data: string }) => void) | null = null;
  onopen = null;
  onerror = null;
  constructor(_url: string) { FakeEventSource.current = this; }
  close() {}
}

function descriptor(overrides: Partial<SolverFieldDescriptor> = {}): SolverFieldDescriptor {
  return {
    project_id: "p1", field_name: "von_mises", format: "vertex_json", basis: null,
    colormap: "viridis", min_value: 0, max_value: 100, unit: "MPa", source: "frd",
    values: [0, 50, 100], node_coords: [[0, 0, 0], [1, 0, 0], [2, 0, 0]],
    ...overrides,
  };
}

function deferred() {
  let resolve!: (value: SolverFieldDescriptor) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<SolverFieldDescriptor>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function setup(loadCases: string[] = []) {
  let version = "v1";
  let payload = descriptor();
  let hasResults = true;
  let hasProjects = true;
  const project = (id = "p1"): ProjectRecord => ({
    id, name: id, status: "ready", created_at: "v0", updated_at: version,
  });
  vi.clearAllMocks();
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
  vi.mocked(api.listProjects).mockImplementation(async () => hasProjects ? [project(), project("p2")] : []);
  vi.mocked(api.getProject).mockImplementation(async (id) => ({
    project: project(id), members: [],
    // Only the result-availability and load-case fields are used in this fixture.
    cae: { present: true, results_available: hasResults, result_summary: {
      status: { has_results: hasResults },
      load_cases: loadCases.map((id) => ({ id, name: id })),
    } },
  } as unknown as ProjectSummary));
  vi.mocked(api.getFieldDescriptor).mockReset().mockImplementation(async (id, field, loadCase) => ({
    ...payload, project_id: id, field_name: field, load_case_id: loadCase ?? null,
  }));
  return {
    async refresh(nextVersion: string, nextPayload = descriptor(), results = true) {
      version = nextVersion;
      payload = nextPayload;
      hasResults = results;
      await act(async () => FakeEventSource.current.onmessage?.({
        data: JSON.stringify({ type: "project_changed", project_id: "p1" }),
      }));
    },
    clearProjects() { hasProjects = false; },
  };
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each<[string, Partial<SolverFieldDescriptor>]>([
  ["values", { values: [0, 75, 100] }],
  ["coordinates", { node_coords: [[0, 0, 0], [1, 1, 0], [2, 0, 0]] }],
])("refreshes equal-metadata changed %s after same-project evidence update", async (_kind, change) => {
  const fixture = setup();
  const { result, rerender } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor?.values).toEqual([0, 50, 100]));
  const calls = vi.mocked(api.getFieldDescriptor).mock.calls.length;
  const next = descriptor(change);
  await fixture.refresh("v2", next);
  await waitFor(() => expect(result.current.summary?.project.updated_at).toBe("v2"));
  await waitFor(() => expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls + 1));
  await waitFor(() => expect(result.current.activeFieldDescriptor).toMatchObject(next));

  rerender();
  await act(async () => result.current.setNotice({ tone: "info", title: "Unrelated", detail: "" }));
  await fixture.refresh("v2", next);
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls + 1);
});

it.each(["success", "failure"])("ignores a superseded version's late %s", async (outcome) => {
  const fixture = setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor).not.toBeNull());
  const pending = deferred();
  vi.mocked(api.getFieldDescriptor).mockImplementationOnce(() => pending.promise);
  const calls = vi.mocked(api.getFieldDescriptor).mock.calls.length;
  await fixture.refresh("v2");
  await waitFor(() => expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls + 1));
  const latest = descriptor({ values: [0, 90, 100] });
  await fixture.refresh("v3", latest);
  await waitFor(() => expect(result.current.activeFieldDescriptor?.values).toEqual(latest.values));
  await act(async () => {
    if (outcome === "success") pending.resolve(descriptor({ values: [0, 10, 100] }));
    else pending.reject(new Error("old failure"));
  });
  expect(result.current.activeFieldDescriptor?.values).toEqual(latest.values);
});

it.each(["project", "field", "load-case"])("loads a new %s and ignores a late prior selection", async (selection) => {
  setup(["step-1", "step-2"]);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor?.load_case_id).toBe("step-1"));
  const pending = deferred();
  vi.mocked(api.getFieldDescriptor).mockImplementationOnce(() => pending.promise);
  await act(async () => result.current.setSelectedCaeField("displacement"));
  expect(api.getFieldDescriptor).toHaveBeenLastCalledWith("p1", "displacement", "step-1");
  await act(async () => {
    if (selection === "project") await result.current.refreshProjects("p2");
    else if (selection === "field") result.current.setSelectedCaeField("stress");
    else result.current.setSelectedLoadCaseId("step-2");
  });
  const expected = {
    project_id: selection === "project" ? "p2" : "p1",
    field_name: selection === "field" ? "stress" : "displacement",
    load_case_id: selection === "load-case" ? "step-2" : "step-1",
  };
  await waitFor(() => expect(result.current.activeFieldDescriptor).toMatchObject(expected));
  await act(async () => pending.resolve(descriptor({ values: [0, 5, 100] })));
  expect(result.current.activeFieldDescriptor).toMatchObject(expected);
  expect(result.current.activeFieldDescriptor?.values).toEqual([0, 50, 100]);
});

it("clears on no results and suppresses a pending response", async () => {
  const fixture = setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor).not.toBeNull());
  const pending = deferred();
  vi.mocked(api.getFieldDescriptor).mockImplementationOnce(() => pending.promise);
  await act(async () => result.current.setSelectedCaeField("displacement"));
  await fixture.refresh("v2", descriptor(), false);
  await waitFor(() => expect(result.current.activeFieldDescriptor).toBeNull());
  await act(async () => pending.resolve(descriptor()));
  expect(result.current.activeFieldDescriptor).toBeNull();
  await fixture.refresh("v3");
  await waitFor(() => expect(result.current.activeFieldDescriptor?.field_name).toBe("displacement"));
});

it("clears a failed refresh and recovers on the next version", async () => {
  const fixture = setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor).not.toBeNull());
  vi.mocked(api.getFieldDescriptor).mockRejectedValueOnce(new Error("offline"));
  await fixture.refresh("v2");
  await waitFor(() => expect(result.current.activeFieldDescriptor).toBeNull());
  await fixture.refresh("v3");
  await waitFor(() => expect(result.current.activeFieldDescriptor).not.toBeNull());
});

it("clears for no field or no project without fetching", async () => {
  const fixture = setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor).not.toBeNull());
  const calls = vi.mocked(api.getFieldDescriptor).mock.calls.length;
  await act(async () => result.current.setSelectedCaeField(""));
  expect(result.current.activeFieldDescriptor).toBeNull();
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls);
  fixture.clearProjects();
  await act(async () => result.current.refreshProjects());
  await act(async () => result.current.setSelectedCaeField("von_mises"));
  expect(result.current.selectedId).toBeNull();
  expect(result.current.activeFieldDescriptor).toBeNull();
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls);
});
