/** @vitest-environment happy-dom */
import { act, cleanup, fireEvent, render, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api } from "../api";
import { loadProjectSummary } from "../loadProjectSummary";
import type { ProjectRecord, ProjectSummary, SolverFieldDescriptor } from "../types";
import { useWorkbenchApp } from "./useWorkbenchApp";
import { AppChrome } from "./AppChrome";
import { I18nProvider } from "../i18n";

vi.mock("../components/ModelViewer", () => ({
  ModelViewer: ({ fieldDescriptor, caeSetupOverlay }: React.ComponentProps<typeof import("../components/ModelViewer").ModelViewer>) =>
    <div data-testid="model">{fieldDescriptor?.field_name} {caeSetupOverlay?.setup_source}</div>,
}));

// Settings are outside this test's scope; do not hydrate credentials/storage.
vi.mock("./useRuntimeSettings", () => ({ useRuntimeSettings: () => ({
  applyRuntimeSnapshot: vi.fn(), runtime: null, runtimeNotice: null,
}) }));
vi.mock("../api", async (original) => {
  const actual = await original<typeof import("../api")>();
  return { api: { ...actual.api, runtime: vi.fn(async () => ({})),
    listProjects: vi.fn(), getProject: vi.fn(), getFieldDescriptor: vi.fn(), getCaeSetupOverlay: vi.fn(), listAgenticGrants: vi.fn(), putViewing: vi.fn(async () => ({})),
  } };
});

class FakeEventSource {
  static current: FakeEventSource;
  onmessage: ((event: { data: string }) => void) | null = null;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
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

function deferred<T = SolverFieldDescriptor>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function setup(loadCases: string[] = [], review?: ProjectSummary["design_review"]) {
  let version = "v1";
  let payload = descriptor();
  let hasResults = true;
  let hasProjects = true;
  const project = (id = "p1"): ProjectRecord => ({
    id, name: id, status: "ready", created_at: "v0", updated_at: version,
  });
  vi.clearAllMocks();
  vi.mocked(api.getCaeSetupOverlay).mockReset().mockResolvedValue({ available: false });
  vi.mocked(api.listAgenticGrants).mockResolvedValue({ grants: [] });
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
  vi.mocked(api.listProjects).mockImplementation(async () => hasProjects ? [project(), project("p2")] : []);
  vi.mocked(api.getProject).mockImplementation(async (id) => ({
    project: project(id), members: [],
    design_review: id === "p1" ? review : undefined,
    viewer_url: review ? "/preview.stl" : undefined,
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
    setReview(next: ProjectSummary["design_review"]) { review = next; },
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

const selectionKey = "aieng.selectedProjectId";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.removeItem(selectionKey);
  history.replaceState(null, "", "/");
});

it.each([
  ["imported STEP", ["geometry/source.step", "geometry/normalized.step"], "glb"],
  ["embedded STL", ["geometry/source.step", "geometry/normalized.step", "geometry/preview.stl"], "stl"],
  ["both previews", ["geometry/source.step", "geometry/normalized.step", "geometry/preview.stl", "geometry/preview.glb"], "glb"],
  ["archived edit", ["geometry/source.step", "geometry/generated.step", "geometry/source.py", "geometry/preview.stl", "geometry/preview.glb"], "glb"],
  ["generated STL", ["geometry/generated.step", "geometry/preview.stl"], "stl"],
  ["preview alone", ["geometry/preview.glb"], "glb"],
  ["edit without preview", ["geometry/source.step", "geometry/normalized.step", "geometry/generated.step"], null],
  ["no CAD", ["manifest.json"], null],
  ["edited base", ["geometry/source.step", "geometry/normalized.step", "geometry/source.py"], null],
] as const)("opens a solved package with %s via the composed summary", async (_, paths, preview) => {
  setup();
  const get = vi.fn(async (path: string) => {
    if (path === "/api/projects") return [{ id: "p1", status: "converted", updated_at: "v1" }];
    if (path.endsWith("/cae-result-summary")) return { status: { has_results: true } };
    if (path.endsWith("/artifact-manifest")) return { artifacts: paths.map(path => ({ path })) };
    return { exists: !/design_review|protected_regions/.test(path), parsed_json: {} };
  });
  vi.mocked(api.getProject).mockImplementation(id =>
    loadProjectSummary(id, get as unknown as Parameters<typeof loadProjectSummary>[1]));
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.summary_mode).toBe("composed"));
  expect(result.current.savedStepPreview).toBe(Boolean(preview && paths.some(path => path.endsWith(".step"))));
  if (preview) {
    expect(result.current.effectiveViewerUrl).toContain("/api/projects/p1/cad-preview");
    expect(result.current.effectiveViewerFormat).toBe(preview);
  } else {
    expect(result.current.effectiveViewerUrl).toBeNull();
  }
  expect(get).not.toHaveBeenCalledWith("/api/projects/p1");
});

it.each([{ id: "p2" }, { updated_at: "old" }])("does not label a mismatched STEP summary %o", async mismatch => {
  setup();
  const summary = await api.getProject("p1");
  Object.assign(summary.project, mismatch);
  summary.members = ["geometry/generated.step", "geometry/preview.glb"];
  vi.mocked(api.getProject).mockResolvedValueOnce(summary);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary).toBe(summary));
  expect(result.current.savedStepPreview).toBe(false);
});

it("drops the packaged edit preview when switching to a project without one", async () => {
  setup();
  const edited = await api.getProject("p1");
  edited.project.status = "converted";
  edited.members = ["geometry/generated.step", "geometry/preview.glb"];
  vi.mocked(api.getProject).mockResolvedValueOnce(edited);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.effectiveViewerUrl).toBe("/api/projects/p1/cad-preview?v=v1"));
  await act(async () => result.current.refreshProjects("p2"));
  expect(result.current.effectiveViewerUrl).toBeNull();
  expect(result.current.effectiveViewerFormat).toBeNull();
});

it("restores an explicit project switch on same-tab reload without first loading p1", async () => {
  setup();
  const view = renderHook(useWorkbenchApp);
  await waitFor(() => expect(view.result.current.summary?.project.id).toBe("p1"));
  await act(async () => view.result.current.refreshProjects("p2"));
  view.unmount();
  vi.mocked(api.getProject).mockClear();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p2"));
  expect(vi.mocked(api.getProject).mock.calls).toEqual([["p2"]]);
});

it("replaces a removed session project without requesting it", async () => {
  setup();
  sessionStorage.setItem(selectionKey, JSON.stringify("removed"));
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  expect(vi.mocked(api.getProject).mock.calls).toEqual([["p1"]]);
  expect(sessionStorage.getItem(selectionKey)).toBe(JSON.stringify("p1"));
});

it.each(["?project=p1", "?embed=vscode", "?embed=vscode&project=p1"])(
  "does not restore a session project over %s", async (query) => {
    setup();
    sessionStorage.setItem(selectionKey, JSON.stringify("p2"));
    history.replaceState(null, "", query);
    const { result } = renderHook(useWorkbenchApp);
    await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  },
);

it("allows selection without session storage", async () => {
  setup();
  vi.stubGlobal("sessionStorage", undefined);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  await act(async () => result.current.refreshProjects("p2"));
  expect(result.current.summary?.project.id).toBe("p2");
});

const ready: ProjectSummary["design_review"] = {
  status: "ready", schema_version: "1.0", title: "Plate check", decision: "Revise thickness",
  details: ["Above target"], limitations: ["Static only"], peak_mm: 100,
  field: "displacement", run_id: "run_002",
};

function TestViewer() {
  return <I18nProvider><AppChrome app={useWorkbenchApp()} /></I18nProvider>;
}

it("uses the imported VTU without FRD, compares snapshots and opens the previous project", async () => {
  setup();
  const project = await api.getProject("p1");
  project.members = ["simulation/external_study.json"];
  project.viewer_url = "/model.glb";
  Object.assign(project.cae!, { results_available: false, result_summary: null });
  const previous = await api.getProject("p2");
  vi.mocked(api.getProject).mockImplementation(async id => id === "p1" ? project : previous);
  const metrics = { peak_mpa: 100, peak_mm: 0.3, volume_mm3: 1250, force_n: [1, 2, 3] };
  vi.spyOn(api, "getProjectArtifact").mockResolvedValue({
    exists: true, path: project.members[0], media_type: "application/json", warnings: [],
    parsed_json: { source: "text-to-cad", ...metrics, previous: { ...metrics, peak_mpa: 80, project_id: "p2" } },
  });
  const vtu = descriptor({ source: "vtu", basis: "vtu_point_data" });
  vi.mocked(api.getFieldDescriptor).mockResolvedValueOnce(vtu)
    .mockResolvedValueOnce({ ...vtu, field_name: "disp_magnitude", unit: "mm" });
  const view = render(<TestViewer />);
  await view.findByText("Adjust");
  expect(view.getByText(/External VTU/)).toBeTruthy();
  expect(view.queryByText("Not solved yet")).toBeNull();
  expect(view.getByTestId("model").textContent).toContain("von_mises");
  const picker = view.getByLabelText("Result field");
  fireEvent.change(picker, { target: { value: "disp_magnitude" } });
  await waitFor(() => expect(view.getByTestId("model").textContent).toContain("disp_magnitude"));
  fireEvent.click(view.getByRole("tab", { name: "Compare" }));
  expect(view.getByText("+25.0%")).toBeTruthy();
  expect(view.getByText("mm³")).toBeTruthy();
  fireEvent.click(view.getByRole("button", { name: "Open before: p2" }));
  await waitFor(() => expect(api.getProject).toHaveBeenLastCalledWith("p2"));
  await waitFor(() => expect(view.queryByText(/External VTU/)).toBeNull());
  sessionStorage.removeItem("aieng.inspector.tab");
});

it("does not paint or compare a stale imported study", async () => {
  setup();
  const project = await api.getProject("p1");
  project.members = ["simulation/external_study.json"];
  vi.mocked(api.getProject).mockResolvedValue(project);
  vi.spyOn(api, "getProjectArtifact").mockResolvedValue({
    exists: false, path: project.members[0], media_type: "application/json", warnings: ["External study is stale"],
  });
  const view = render(<TestViewer />);
  await view.findByText("External study unavailable");
  expect(api.getFieldDescriptor).not.toHaveBeenCalled();
  expect(view.queryByLabelText("Result field")).toBeNull();
});

it("shows STEP recovery on reopening a marked project, but retains unmarked geometry", async () => {
  const { refresh } = setup();
  const entities = { faces: [{ id: "f", body_id: "body", area_mm2: 42 }] };
  const graph = vi.spyOn(api, "getBrepGraph").mockResolvedValue({ topology_unavailable: true, entities });
  const view = render(<TestViewer />);
  await view.findByText(/Enable CAD support, then reimport the original STEP file as a new project/);
  expect(view.queryByText("1 faces")).toBeNull();
  expect(view.queryByText("This project has no model yet")).toBeNull();

  graph.mockResolvedValue({ entities });
  await refresh("v2");
  fireEvent.click(await view.findByRole("button", { name: "Faces of body" }));
  expect(view.getByText("42 mm²")).toBeTruthy();
  expect(view.queryByText(/Enable CAD support/)).toBeNull();
});

it.each([
  ["executed_solver_result", "setup_changed", "Setup changed", "last setup change"],
  ["stale_geometry", "setup_changed", "Outdated: model changed", "last model change"],
  ["executed_solver_result", "solver_rerun_completed", "Solver result", null],
] as const)("labels the contour and peaks for %s / %s", async (tier, reason, label, warning) => {
  setup();
  const project = await api.getProject("p1");
  Object.assign(project.cae!.result_summary!, {
    result_contract: { claim_tier: tier, completed_solver_run_ids: ["run_001"] },
    revalidation_status: { requires_revalidation: Boolean(warning), reason },
    computed_values: { max_von_mises_stress: { value: 10, unit: "MPa" } },
  });
  vi.mocked(api.getProject).mockResolvedValue(project);
  const view = render(<TestViewer />);
  await view.findByText("Adjust");
  expect(view.getByText(label)).toBeTruthy();
  expect(view.getByText(warning ? "Past solve" : "Solved")).toBeTruthy();
  const legend = view.container.querySelector(".viewer-legend-warning");
  if (warning) expect(legend?.textContent).toContain(warning);
  else expect(legend).toBeNull();
  const facts = view.container.querySelector(".wb-status-facts")?.textContent;
  expect(facts).toContain("Peak stress");
  expect(facts?.includes("Historical results")).toBe(Boolean(warning));
});

it("withholds verdicts while switching projects and when the new summary fails", async () => {
  setup();
  const view = render(<TestViewer />);
  await view.findByText("No run recorded");
  const pending = deferred<ProjectSummary>();
  vi.mocked(api.getProject).mockReturnValueOnce(pending.promise);
  fireEvent.click(view.getByTitle("Switch project"));
  fireEvent.click(view.getByText("p2"));
  await waitFor(() => expect(view.getByTitle("Switch project").textContent).toContain("p2"));
  const verdicts = () => view.container.querySelector(".wb-verdicts")?.textContent;
  expect(verdicts()).toBe("Loading results…");
  await act(async () => pending.reject(new Error("offline")));
  expect(verdicts()).toBe("Results unavailable");
});

it("hands off a setup task to the connected agent and keeps it selectable if copying fails", async () => {
  setup();
  vi.mocked(api.getProject).mockResolvedValue({
    project: { id: "p1", name: "plate", status: "ready", created_at: "v0", updated_at: "v1" },
    members: ["manifest.json"], viewer_url: "/preview.stl",
  } as ProjectSummary);
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValueOnce().mockRejectedValueOnce(new Error("denied"));
  const view = render(<TestViewer />);
  fireEvent.click(await view.findByRole("button", { name: "Start with an analysis setup" }));
  view.getByText("Not solved yet");
  expect(view.queryByText("No targets set")).toBeNull();
  const button = view.getByRole("button", { name: "Copy task for agent" });
  fireEvent.click(button);
  await view.findByText(/^Copied\./);
  expect(write).toHaveBeenCalledWith(expect.stringMatching(/material, loads, constraints.*Do not run the solver/));
  fireEvent.click(button);
  await view.findByText("Copy the text below manually.");
  expect(view.getByText((_, node) => node?.tagName === "CODE" && node.textContent === write.mock.calls[0][0])).toBeTruthy();

  await act(async () => FakeEventSource.current.onmessage?.({
    data: JSON.stringify({
      type: "approval_requested", project_id: "p1",
      payload: { agentic_permission_id: "perm", tool_name: "cae.solve" },
    }),
  }));
  await view.findByRole("button", { name: "Approve" });
  expect(view.getByLabelText("Workbench project status").textContent).toContain("1 waiting");
});

it("copies a face with both IDs only once its graph and revision are current", async () => {
  const { refresh } = setup();
  const graph = { geometry_id: "g", revision_id: "r1", entities: { faces: [{ id: "f", radius_mm: 3 }] } };
  const getGraph = vi.spyOn(api, "getBrepGraph").mockResolvedValue(graph);
  const diff = vi.spyOn(api, "getEditDiff").mockResolvedValue({ available: false, geometry_id: "g", revision_id: "r1" });
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.selectionRevision?.revisionId).toBe("r1"));
  act(() => result.current.select({ pointer: "@face:f", label: "bore", surface_type: "cylinder", roles: [] }));
  const view = render(<I18nProvider><AppChrome app={result.current} /></I18nProvider>);
  fireEvent.change(view.getByLabelText("Goal"), { target: { value: "Measure this" } });
  fireEvent.click(view.getByRole("button", { name: "Copy task for agent" }));
  await view.findByText(/^Copied\./);
  expect(write.mock.calls[0][0]).toContain("@face:f");
  expect(write.mock.calls[0][0]).toContain("geometry_id: g, revision_id: r1");

  const pendingGraph = deferred<typeof graph>();
  const pendingDiff = deferred<Awaited<ReturnType<typeof api.getEditDiff>>>();
  getGraph.mockReturnValueOnce(pendingGraph.promise);
  diff.mockReturnValueOnce(pendingDiff.promise);
  await refresh("v2");
  expect(result.current.selectionRevision).toBeNull();
  await act(async () => pendingGraph.resolve({ ...graph, revision_id: "r2" }));
  expect(result.current.selectionRevision).toBeNull();
  expect(result.current.selection).toEqual([]);
  await act(async () => pendingDiff.resolve({ available: false, geometry_id: "g", revision_id: "r2" }));
  expect(result.current.selectionRevision?.revisionId).toBe("r2");

  const unchecked = deferred<typeof graph>();
  getGraph.mockReturnValueOnce(unchecked.promise);
  diff.mockResolvedValueOnce({ available: false, geometry_id: "g", revision_id: "r3" });
  await refresh("v3");
  expect(result.current.revision?.revisionId).toBe("r3");
  expect(result.current.selectionRevision).toBeNull();
  await act(async () => unchecked.resolve({ ...graph, revision_id: "r3" }));
  expect(result.current.selectionRevision?.revisionId).toBe("r3");
});

it("offers one file picker in the empty viewer and imports the chosen file", async () => {
  setup().clearProjects();
  const project: ProjectRecord = {
    id: "p1", name: "plate", status: "ready", created_at: "v0", updated_at: "v1",
  };
  vi.mocked(api.getProject).mockResolvedValue({ project, members: [] } as ProjectSummary);
  const create = vi.spyOn(api, "createProject").mockImplementation(async () => {
    vi.mocked(api.listProjects).mockResolvedValue([project]);
    return project;
  });
  const pending = deferred<Awaited<ReturnType<typeof api.uploadFile>>>();
  const upload = vi.spyOn(api, "uploadFile").mockReturnValueOnce(pending.promise);
  const view = render(<TestViewer />);
  const picker = await view.findByLabelText("Choose a CAD or .aieng file");
  expect(picker.closest(".viewer-pane")).toBeTruthy();
  expect(create).not.toHaveBeenCalled();
  expect(view.queryByText("Packet")).toBeNull();
  const file = new File(["fixture"], "plate.step");
  fireEvent.change(picker, { target: { files: [file] } });
  await waitFor(() => expect(upload).toHaveBeenCalledWith("p1", file));
  expect(create).toHaveBeenCalledWith("plate");
  expect(view.getByText("Importing…").closest('[role="status"]')).toBeTruthy();
  expect(view.queryByText("Open a model to start")).toBeNull();
  expect(view.queryByText("This project has no model yet")).toBeNull();
  expect(view.queryByText(/Build a CNC/)).toBeNull();
  await act(async () => pending.reject(new Error("Upload failed")));
  expect(view.getByText("Operation failed")).toBeTruthy();
  expect(view.getByText("This project has no model yet")).toBeTruthy();
  const retry = view.getByLabelText("Choose a CAD or .aieng file");
  fireEvent.change(retry, { target: { files: [file] } });
  await view.findByText("STEP import complete");
  expect(view.queryByText("Importing…")).toBeNull();
});

it("refreshes the selected project's edit sidecar on sweep completion without a timestamp change", async () => {
  setup();
  const first = { edit_comparison: { status: "incomplete", reason: "Old evidence" } };
  const summary = vi.spyOn(api, "getDesignStudySummary").mockResolvedValue(first);
  const view = render(<TestViewer />);
  fireEvent.click(await view.findByRole("tab", { name: "Compare" }));
  fireEvent.click(await view.findByText("Optimization study"));
  expect(view.getByText("Old evidence")).toBeTruthy();
  const pending = deferred<Record<string, unknown>>();
  summary.mockReturnValueOnce(pending.promise);
  const sweep = (project_id: string) => act(async () => FakeEventSource.current.onmessage?.({
    data: JSON.stringify({ type: "tool_completed", project_id, tool: "opt.sizing_sweep", status: "ok" }),
  }));
  await sweep("p2");
  expect(summary).toHaveBeenCalledTimes(1);
  await sweep("p1");
  expect(summary).toHaveBeenCalledTimes(2);
  expect(view.queryByText("Old evidence")).toBeNull();
  await act(async () => pending.resolve({ edit_comparison: { status: "incomplete", reason: "New evidence" } }));
  expect(view.getByText("New evidence")).toBeTruthy();
  summary.mockResolvedValueOnce({ edit_comparison: null });
  await activity("project_changed", "p1");
  expect(summary).toHaveBeenCalledTimes(3);
  expect(view.queryByText("New evidence")).toBeNull();
});

it("shows only the reviewed displacement, preserves geometry choice and withdraws incomplete evidence", async () => {
  const fixture = setup(["legacy-step"], ready);
  vi.mocked(api.getCaeSetupOverlay).mockResolvedValue({ available: true, setup_source: "saved-setup" });
  const view = render(<TestViewer />);
  await view.findByLabelText("Displacement scale");
  expect(view.getByTestId("model").textContent).toBe("disp_magnitude saved-setup");
  expect(view.queryByLabelText("Project inspector")).toBeNull();
  expect(view.container.textContent).not.toMatch(/stress|Von Mises|demo evidence/i);
  expect(view.getByText(/Revise thickness/)).toBeTruthy();
  fireEvent.click(view.getByText(/Review details/));
  expect(view.getByText("Static only").closest("details")?.open).toBe(true);
  expect(view.getByText("Above target")).toBeTruthy();
  fireEvent.click(view.getByLabelText("Displacement magnitude"));
  await fixture.refresh("v2");
  expect(view.queryByLabelText("Displacement scale")).toBeNull();
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(1);
  fireEvent.click(view.getByLabelText("Displacement magnitude"));
  await view.findByLabelText("Displacement scale");
  fixture.setReview({ status: "incomplete", reason: "Missing FRD" });
  await fixture.refresh("v3");
  expect(view.getByText(/Missing FRD/)).toBeTruthy();
  expect(view.queryByLabelText("Project inspector")).toBeNull();
  expect(view.getByText("Review incomplete")).toBeTruthy();
  expect(view.getByText("Geometry only")).toBeTruthy();
  expect(view.getByLabelText("Workbench project status").textContent).toContain("incomplete");
  expect(view.container.querySelector(".viewer-pane")?.textContent).not.toMatch(/stress|verified|ready|result evidence/i);
  expect(view.queryByText(/Revise thickness/)).toBeNull();
  expect(view.getByTestId("model").textContent?.trim()).toBe("");
  expect(vi.mocked(api.getFieldDescriptor).mock.calls).toEqual([
    ["p1", "disp_magnitude", null], ["p1", "disp_magnitude", null],
  ]);
  fireEvent.click(view.getByRole("button", { name: "p1" }));
  fireEvent.click(view.getByText("p2"));
  await view.findByLabelText("Project inspector");
  expect(view.getByLabelText("Result field")).toBeTruthy();
});

it("replaces the package success toast with the saved review, but keeps it for legacy imports", async () => {
  const fixture = setup([], { status: "incomplete", reason: "Missing FRD" });
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.selectedId).toBe("p1"));
  const file = new File([], "example.aieng");
  await act(async () => result.current.runWorkbenchImportFlow(file, "p1"));
  expect(result.current.notice).toBeNull();
  fixture.setReview(ready);
  await act(async () => result.current.runWorkbenchImportFlow(file, "p1"));
  expect(result.current.notice).toBeNull();
  fixture.setReview(undefined);
  await act(async () => result.current.runWorkbenchImportFlow(file, "p1"));
  expect(result.current.notice?.title).toBe(".aieng package ready");
});

it("keeps a legacy selection separate across project switches", async () => {
  setup([], ready);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor?.field_name).toBe("disp_magnitude"));
  await act(async () => result.current.refreshProjects("p2"));
  expect(result.current.designReview).toBeUndefined();
  expect(result.current.activeFieldDescriptor?.field_name).toBe("von_mises");
  await act(async () => result.current.setSelectedCaeField("sxx"));
  await act(async () => result.current.refreshProjects("p1"));
  expect(result.current.activeFieldDescriptor?.field_name).toBe("disp_magnitude");
  await act(async () => result.current.refreshProjects("p2"));
  expect(result.current.activeFieldDescriptor?.field_name).toBe("sxx");
});

it("rejects synthetic fallback instead of presenting it as saved evidence", async () => {
  setup([], ready);
  vi.mocked(api.getFieldDescriptor).mockResolvedValueOnce(descriptor({
    field_name: "disp_magnitude", source: "synthetic", format: "vertex_synthetic",
  }));
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.designReview?.status).toBe("incomplete"));
  expect(result.current.activeFieldDescriptor).toBeNull();
});

async function activity(type: string, project_id?: string, tool = "cae.run_solver") {
  await act(async () => FakeEventSource.current.onmessage?.({
    data: JSON.stringify({ type, project_id, tool, status: "completed" }),
  }));
}

it("restores shared picks on open, activity and return without echoing them or camera changes", async () => {
  setup([], ready);
  const identity = { geometry_id: "g", revision_id: "r1" };
  vi.spyOn(api, "getBrepGraph").mockResolvedValue({ ...identity, entities: { faces: [{ id: "f" }] } });
  vi.spyOn(api, "getEditDiff").mockResolvedValue({ available: false, ...identity });
  const put = vi.spyOn(api, "putSelection").mockResolvedValue({});
  const saved = {
    ...identity, selection_state: "current",
    selection: { items: [{ pointer: "@face:f", kind: "face", face_ids: ["f"] }] },
  } satisfies Awaited<ReturnType<typeof api.getSelection>>;
  const get = vi.spyOn(api, "getSelection").mockResolvedValue(saved);
  vi.useFakeTimers();
  const { result } = renderHook(useWorkbenchApp);
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(result.current.highlightedFaceIds.has("f")).toBe(true);
  expect(result.current.selectionShared).toBe(true);
  act(() => result.current.setViewAxes({ right: [1, 0, 0], up: [0, 0, 1] }));
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  const empty = { ...identity, selection_state: "none", selection: null } as const;
  get.mockResolvedValue(empty);
  await activity("selection_changed", "p1");
  expect(result.current.selection).toEqual([]);
  get.mockResolvedValue(saved);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  expect(result.current.highlightedFaceIds.has("f")).toBe(true);
  expect(put).not.toHaveBeenCalled();
  get.mockResolvedValue(empty);
  act(() => result.current.clearSelection());
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(put).toHaveBeenCalledWith("p1", expect.objectContaining({ items: [] }), expect.anything());
  expect(put).toHaveBeenCalledTimes(1);
});

it("keeps a pick through an edit but never shares it across a conversion or project switch", async () => {
  const { refresh } = setup([], ready);
  const graph = vi.spyOn(api, "getBrepGraph").mockResolvedValue({ geometry_id: "g", revision_id: "r1", entities: { faces: [{ id: "f", radius_mm: 3 }] } });
  const diff = vi.spyOn(api, "getEditDiff").mockResolvedValue({ available: false, geometry_id: "g", revision_id: "r1" });
  const put = vi.spyOn(api, "putSelection").mockResolvedValue({});
  const get = vi.spyOn(api, "getSelection").mockRejectedValue(new Error("offline"));
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.brepSnapshot?.faces.f).toBeTruthy());
  const pick = { pointer: "@face:f", label: "bore", surface_type: "cylinder", roles: [] };
  act(() => result.current.select(pick));
  await refresh("v2");
  await activity("project_changed", "p2", "aieng.convert");
  expect(result.current.highlightedFaceIds.has("f")).toBe(true);
  await activity("viewer_asset_changed", "p1");
  expect(result.current.effectiveViewerUrl).toContain("cad-preview");

  const pending = deferred<ProjectSummary>();
  const snapshot = result.current.summary!;
  vi.mocked(api.getProject).mockReturnValueOnce(pending.promise);
  graph.mockResolvedValue({ geometry_id: "g", revision_id: "r2", entities: { faces: [{ id: "f", radius_mm: 7 }] } });
  diff.mockResolvedValue({ available: false, geometry_id: "g", revision_id: "r2" });
  const oldPick = result.current.select;
  await activity("project_changed", "p1", "aieng.convert");
  expect(result.current.selection).toEqual([]);
  expect(result.current.brepSnapshot).toBeNull();
  await act(async () => pending.resolve(snapshot));
  expect(result.current.effectiveViewerUrl).toContain("/preview.stl");
  expect(result.current.brepSnapshot?.faces.f.radius_mm).toBe(7);
  act(() => oldPick(pick));
  expect(put).not.toHaveBeenCalledWith("p1", expect.objectContaining({ revision_id: "r2" }), expect.anything());
  act(() => result.current.select(pick));
  expect(result.current.highlightedFaceIds.has("f")).toBe(true);
  await waitFor(() => expect(put).toHaveBeenCalledWith("p1", expect.objectContaining({
    revision_id: "r2", items: [expect.objectContaining({ detail: "R7 mm" })],
  }), expect.anything()));
  const previous = result.current.select;
  put.mockClear();
  vi.useFakeTimers();
  await act(async () => result.current.refreshProjects("p2"));
  act(() => previous(pick));
  expect(result.current.selection).toEqual([]);
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(put).not.toHaveBeenCalled();
  await act(async () => result.current.refreshProjects("p1"));
  act(() => previous(pick));
  expect(result.current.selection).toEqual([]);
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(put).not.toHaveBeenCalled();
  get.mockResolvedValue({
    geometry_id: "g", revision_id: "r2", selection_state: "current",
    selection: { items: [{ pointer: "@face:f", kind: "face", face_ids: ["f"] }] },
  });
  act(() => result.current.select(pick));
  expect(result.current.selectionShared).toBe(false);
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(put).toHaveBeenCalledTimes(1);
  expect(result.current.selectionShared).toBe(true);
});

it("refreshes only active grants on consumption and only project data on solver change", async () => {
  setup();
  const grant = { project_id: "p1", id: "g1", tools: ["cae.run_solver"], expires_at: Date.now() / 1000 + 300 };
  vi.mocked(api.listAgenticGrants).mockResolvedValueOnce({ grants: [{ ...grant, remaining_calls: 2 }] })
    .mockResolvedValueOnce({ grants: [{ ...grant, remaining_calls: 1 }] });
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.grants[0]?.remaining_calls).toBe(2));
  await activity("grant_consumed", "p2");
  await activity("grant_consumed");
  await activity("project_changed", "p2");
  await activity("tool_completed", "p1");
  expect(api.listAgenticGrants).toHaveBeenCalledTimes(1);
  await activity("grant_consumed", "p1");
  expect(result.current.grants[0]?.remaining_calls).toBe(1);
  expect(api.getProject).toHaveBeenCalledTimes(1);
  await activity("project_changed", "p1");
  expect(api.getProject).toHaveBeenCalledTimes(2);
  expect(api.listAgenticGrants).toHaveBeenCalledTimes(2);
  await activity("grant_consumed", "p1");
  expect(result.current.grants).toEqual([]);
});

it("updates the load overlay on a new solve even when the geometry is unchanged", async () => {
  setup();
  const overlay = vi.mocked(api.getCaeSetupOverlay);
  overlay.mockResolvedValueOnce({ available: true, setup_source: "first" });
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.caeSetupOverlay?.setup_source).toBe("first"));
  await activity("project_changed", "p2");
  expect(overlay).toHaveBeenCalledTimes(1);

  const next = deferred<{ available: boolean; setup_source: string }>();
  overlay.mockReturnValueOnce(next.promise);
  await activity("project_changed", "p1");
  expect(result.current.caeSetupOverlay).toBeNull();
  await act(async () => next.resolve({ available: true, setup_source: "second" }));
  expect(result.current.caeSetupOverlay?.setup_source).toBe("second");
});

it("reloads the selected field on every active solver completion despite unchanged metadata", async () => {
  setup(["step-1", "step-2"]);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.activeFieldDescriptor?.load_case_id).toBe("step-1"));
  await act(async () => result.current.setSelectedLoadCaseId("step-2"));
  const calls = vi.mocked(api.getFieldDescriptor).mock.calls.length;
  await activity("project_changed", "p2");
  await activity("tool_completed", "p1");
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls);

  const pending = deferred();
  vi.mocked(api.getFieldDescriptor).mockReturnValueOnce(pending.promise);
  await activity("project_changed", "p1");
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls + 1);
  expect(result.current.activeFieldDescriptor).toBeNull();

  const next = descriptor({ load_case_id: "step-2", values: [0, 75, 100] });
  vi.mocked(api.getFieldDescriptor).mockResolvedValueOnce(next);
  await activity("project_changed", "p1");
  expect(api.getFieldDescriptor).toHaveBeenCalledTimes(calls + 2);
  expect(api.getFieldDescriptor).toHaveBeenLastCalledWith("p1", "von_mises", "step-2");
  expect(result.current.activeFieldDescriptor).toEqual(next);
  await act(async () => pending.resolve(descriptor({ load_case_id: "step-2" })));
  expect(result.current.activeFieldDescriptor).toEqual(next);
});

it("does not select a project from a solver event when none is active", async () => {
  const fixture = setup();
  fixture.clearProjects();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(api.listProjects).toHaveBeenCalledOnce());
  await activity("project_changed", "p1");
  expect(api.getProject).not.toHaveBeenCalled();
  expect(result.current.selectedId).toBeNull();
});

it("does not restore an old project's solver summary after switching", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  const old = result.current.summary!;
  const pending = deferred<ProjectSummary>();
  vi.mocked(api.getProject).mockReturnValueOnce(pending.promise);
  await activity("project_changed", "p1");
  await act(async () => result.current.refreshProjects("p2"));
  await act(async () => pending.resolve(old));
  expect(result.current.selectedId).toBe("p2");
  expect(result.current.summary?.project.id).toBe("p2");
});

it("ignores an old project event while the user switch is loading the list", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  const pending = deferred<ProjectRecord[]>();
  vi.mocked(api.listProjects).mockReturnValueOnce(pending.promise);
  const switching = result.current.refreshProjects("p2");
  await activity("project_changed", "p1");
  expect(api.listProjects).toHaveBeenCalledTimes(2);
  await act(async () => { pending.resolve(result.current.projects); await switching; });
  expect(result.current.summary?.project.id).toBe("p2");
});

it("shows only the current project's validation proposal without refreshing saved CAD", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  const emit = (project_id: string, type: string, proposal_id?: string) =>
    act(async () => FakeEventSource.current.onmessage?.({
      data: JSON.stringify({ type, project_id, tool: "cad.validate_subpart", status: "ok", write_files: false, proposal_id }),
    }));
  await emit("p1", "tool_completed", "first");
  await emit("p2", "tool_completed", "other");
  expect(result.current.proposal?.url).toContain("/api/projects/p1/cad-proposal/first");
  await emit("p1", "tool_started");
  await emit("p1", "tool_completed");
  expect(result.current.proposal).toBeNull();
  expect(api.getProject).toHaveBeenCalledTimes(1);
});

it.each(["stream", "selection"])("recovers a proposal with %s ready first and respects dismissal", async first => {
  setup();
  const response = () => Response.json({ proposal_id: "early", updated_at: "v1" });
  vi.mocked(fetch).mockImplementation(async url => String(url).endsWith("/p1/cad-proposal") ? response() : Response.json({}));
  const { result } = renderHook(useWorkbenchApp);
  if (first === "selection") await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  await act(async () => FakeEventSource.current.onmessage?.({ data: JSON.stringify({ type: "connected" }) }));
  await waitFor(() => expect(result.current.proposal?.url).toContain("/p1/cad-proposal/early"));
  act(() => result.current.dismissProposal());
  await act(async () => result.current.refreshProjects("p2"));
  expect(result.current.proposal).toBeNull();
  await act(async () => result.current.refreshProjects("p1"));
  expect(result.current.proposal).toBeNull();
});

it("does not restore a delayed snapshot over a newer live proposal", async () => {
  setup();
  const pending = deferred<Response>();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  vi.mocked(fetch).mockReturnValueOnce(pending.promise);
  await act(async () => FakeEventSource.current.onmessage?.({ data: JSON.stringify({ type: "connected" }) }));
  await act(async () => FakeEventSource.current.onmessage?.({
    data: JSON.stringify({ type: "tool_completed", project_id: "p1", tool: "cad.validate_subpart",
      status: "ok", write_files: false, proposal_id: "new", updated_at: "v1" }),
  }));
  await act(async () => pending.resolve(Response.json({ proposal_id: "old", updated_at: "v1" })));
  expect(result.current.proposal?.url).toContain("/p1/cad-proposal/new");
});

it("catches up on a short stream outage without refetching on initial open", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  const stream = FakeEventSource.current;
  await act(async () => stream.onopen?.());
  expect(api.getProject).toHaveBeenCalledTimes(1);
  await act(async () => stream.onerror?.());
  await act(async () => stream.onopen?.());
  expect(api.getProject).toHaveBeenCalledTimes(2);
});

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

it("offers undo only when the backend can do it, and explains the change that follows", async () => {
  const { refresh } = setup();
  const view = render(<TestViewer />);
  await view.findByRole("button", { name: "Settings" });
  expect(view.queryByRole("button", { name: "Undo" })).toBeNull();

  const state = (revision: string, from: string, before: number, after: number) => ({
    available: true, revision_id: revision, geometry_id: "g", can_undo: true, can_redo: false,
    from_revision_id: from, to_revision_id: revision, certainty: "known" as const, changed_face_ids: ["face_009"],
    facts: [{ kind: "diameter" as const, part: "plate", count: 4, before, after, unit: "mm" }],
  });
  const diff = vi.spyOn(api, "getEditDiff").mockResolvedValue(state("r1", "r0", 5, 6));
  await refresh("v2");
  const undo = await view.findByRole("button", { name: "Undo" });
  expect(view.queryByText(/diameter/)).toBeNull();
  diff.mockResolvedValue(state("r2", "r1", 6, 8));
  await refresh("v3");
  expect(view.getByRole("button", { name: "Redo" })).toHaveProperty("disabled", true);
  await waitFor(() => expect(api.getEditDiff).toHaveBeenLastCalledWith("p1", expect.anything()));

  const post = vi.spyOn(api, "undo").mockResolvedValue({ status: "ok" });
  fireEvent.click(undo);
  await waitFor(() => expect(post).toHaveBeenCalledWith("p1", "r2", false));
  // Keys are ignored until the first step has finished.
  await waitFor(() => expect(undo).toHaveProperty("disabled", false));
  fireEvent.keyDown(document.body, { key: "z", ctrlKey: true });
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
});

it("reports the project on screen, again when the window is returned to", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(api.putViewing).toHaveBeenLastCalledWith("p1"));
  await act(async () => result.current.refreshProjects("p2"));
  expect(api.putViewing).toHaveBeenLastCalledWith("p2");
  vi.mocked(api.putViewing).mockClear();
  window.dispatchEvent(new Event("focus"));
  expect(api.putViewing).toHaveBeenCalledWith("p2");
});

it("switches when the agent shows a project, and a reload stays there", async () => {
  history.replaceState(null, "", "/?project=p1&embed=vscode");
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  await activity("show_project", "p2");
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p2"));
  expect(location.search).toBe("?project=p2&embed=vscode");
});

it("offers a model built elsewhere without taking the user's view", async () => {
  setup([], {} as ProjectSummary["design_review"]);
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.effectiveViewerUrl).toContain("/preview.stl"));
  await activity("viewer_asset_changed", "p2");
  await waitFor(() => expect(result.current.notice?.action?.label).toBe("Show it"));
  expect(result.current.notice?.detail).toBe("p2");
  expect(result.current.selectedId).toBe("p1");
  await act(async () => result.current.notice?.action?.run());
  await waitFor(() => expect(result.current.selectedId).toBe("p2"));
});

it("follows the agent when there is no model to look at", async () => {
  setup();
  const { result } = renderHook(useWorkbenchApp);
  await waitFor(() => expect(result.current.summary?.project.id).toBe("p1"));
  await activity("viewer_asset_changed", "p2");
  await waitFor(() => expect(result.current.selectedId).toBe("p2"));
  expect(result.current.notice).toBeNull();
});
