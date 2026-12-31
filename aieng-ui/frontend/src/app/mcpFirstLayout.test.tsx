/**
 * @vitest-environment happy-dom
 */
import { test, expect, vi, beforeEach, afterEach } from "vitest";
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { useEffect, type ReactNode } from "react";
import { useApprovalState } from "./useApprovalState";

import { api } from "../api";
import { ExportMenu } from "../components/workbench/ExportMenu";
import { AppChrome } from "./AppChrome";

// Source-level assertions for MCP-first architecture constraints
import appChrome from "./AppChrome.tsx?raw";
import workbenchApp from "./useWorkbenchApp.ts?raw";
import projectSwitcher from "../components/workbench/ProjectSwitcher.tsx?raw";

// Mock child components so the layout test focuses on embed-mode behaviour,
// not the internals of heavy subtrees (ViewerPane pulls Three.js, etc.)
vi.mock("../components/common", () => ({ NoticeCenter: () => null }));
vi.mock("../components/PointerText", () => ({
  PointerProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("../components/workbench/ProjectSwitcher", () => ({
  ProjectSwitcher: () => <button data-testid="project-switcher">Projects</button>,
}));
// Its tabs have their own tests; here it must not add requests to the approval sequence.
vi.mock("../components/workbench/Inspector", () => ({
  Inspector: () => <div data-testid="inspector">Inspector</div>,
}));
vi.mock("../components/ViewerPane", () => ({
  ViewerPane: () => <div data-testid="viewer-pane">Viewer</div>,
}));
vi.mock("../components/OptimizationPanel", () => ({
  OptimizationPanel: () => null,
}));
vi.mock("../components/settings/RuntimeSettingsDrawer", () => ({
  RuntimeSettingsDrawer: () => null,
}));

test("the unsaved proposal docks beside the viewer, can be collapsed and dismissed", () => {
  const dismissProposal = vi.fn();
  const app = createMockApp({ selectedId: "p", proposal: { projectId: "p", url: "/proposal.png" }, dismissProposal });
  const view = render(<AppChrome app={app} />);
  expect(view.getByRole("img").getAttribute("src")).toBe("/proposal.png");
  const viewer = view.getByTestId("viewer-pane");
  expect(view.getByRole("img").closest(".wb-side")?.parentElement).toBe(viewer.parentElement);
  const summary = view.getByText("Unsaved proposal");
  expect(view.getByText(/Export uses the saved model.*ask your agent to verify and save it.*hides the preview/)).toBeTruthy();
  const guidance = /Exports use the saved model.*ask your agent to save it first/;
  fireEvent.click(view.getByText("Export"));
  expect(view.getByText(guidance)).toBeTruthy();
  fireEvent.click(view.getByText("Export"));
  fireEvent.click(summary);
  expect(summary.closest("details")?.open).toBe(false);
  fireEvent.click(view.getByText("Export"));
  expect(view.getByText(guidance)).toBeTruthy();
  fireEvent.click(view.getByRole("button", { name: "Dismiss proposal" }));
  expect(dismissProposal).toHaveBeenCalledOnce();
  view.rerender(<AppChrome app={{ ...app, proposal: null }} />);
  expect(view.getByTestId("viewer-pane")).toBe(viewer);
  expect(view.getByText("Model (STEP)")).toBeTruthy();
  expect(view.queryByText(guidance)).toBeNull();
});

function createMockApp(overrides: Partial<Parameters<typeof AppChrome>[0]["app"]> = {}): Parameters<typeof AppChrome>[0]["app"] {
  return {
    pointerContextValue: {},
    notice: null,
    runtimeNotice: null,
    setNotice: vi.fn(),
    setRuntimeNotice: vi.fn(),
    selectedProject: null,
    sidebarCollapsed: false,
    setSidebarCollapsed: vi.fn(),
    setSettingsOpen: vi.fn(),
    busy: false,
    selectedId: null,
    projects: [],
    runBusyTask: vi.fn(),
    refreshProjects: vi.fn(),
    runWorkbenchImportFlow: vi.fn(),
    refreshGeometry: vi.fn(),
    runtimeReady: false,
    runtimeProvider: null,
    liveSyncStatus: "",
    liveSyncDetail: null,
    liveSyncLastEventAt: null,
    pendingApprovals: [],
    grants: [],
    grantsStale: false,
    revokeGrant: vi.fn(),
    resolveApproval: vi.fn(),
    effectiveViewerFormat: null,
    activeFieldDescriptor: null,
    effectiveViewerUrl: null,
    selection: [],
    select: vi.fn(),
    clearSelection: vi.fn(),
    cadGenerationProgress: null,
    highlightedFaceIds: new Set<string>(),
    brepSnapshot: null,
    settingsOpen: false,
    runtime: null,
    runtimeDraft: null,
    runtimeBusy: false,
    llmConfig: null,
    llmReady: false,
    apiKey: "",
    apiKeyHydrated: false,
    updateApiKey: vi.fn(),
    updateRuntimeDraft: vi.fn(),
    updateLlmConfig: vi.fn(),
    applyLlmProviderPreset: vi.fn(),
    restoreDefaultLlmConfig: vi.fn(),
    handleLlmTestResult: vi.fn(),
    runRuntimeTask: vi.fn(),
    restoreRuntimeDefaults: vi.fn(),
    optimizationStudy: null,
    optimizationConvergence: null,
    ...overrides,
  } as unknown as Parameters<typeof AppChrome>[0]["app"];
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const offer = { tools: ["cae.solve", "cae.mesh"], ttl_seconds: 1800, max_calls: 8 };
const setNotice = vi.fn();

function ApprovalWorkbench() {
  const projectId = "project 42";
  const approvals = useApprovalState({ setNotice, projectId });
  useEffect(() => {
    approvals.handleAgentEvent({
      type: "approval_requested", project_id: projectId,
      payload: { agentic_permission_id: "perm", tool_name: "cae.solve", scope_offer: offer },
    });
  }, [approvals.handleAgentEvent]);
  return <AppChrome app={createMockApp({ selectedId: projectId, ...approvals })} />;
}

test("one-click scope shows its cost and refreshes the revocable grant without a pending card", async () => {
  const grant = { id: "g1", project_id: "project 42", tools: offer.tools, remaining_calls: 2, expires_at: Date.now() / 1000 + 1700 };
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ grants: [] }))
    .mockResolvedValueOnce(Response.json({ approved: true }))
    .mockResolvedValueOnce(Response.json({ grants: [
      grant, { ...grant, project_id: "other" }, { ...grant, expires_at: 1 }, { ...grant, remaining_calls: 0 },
    ] }))
    .mockResolvedValueOnce(new Response("offline", { status: 503 }))
    .mockResolvedValueOnce(Response.json({ ok: true }))
    .mockResolvedValueOnce(Response.json({ grants: [] }));
  vi.stubGlobal("fetch", fetch);
  const view = render(<ApprovalWorkbench />);
  view.getByText("Project: project 42");
  view.getByText("cae.solve, cae.mesh");
  view.getByText(/Includes this call.*multiple solves/);
  fireEvent.click(view.getByRole("button", { name: /Allow up to 3 tool calls · 30 min/ }));
  expect(fetch).toHaveBeenCalledWith("/api/agent/agentic/permission/perm/resolve", expect.objectContaining({
    method: "POST", body: JSON.stringify({ approved: true, scope: { tools: offer.tools, max_calls: 3 } }),
  }));
  await view.findByText(/2 tool calls left/);
  expect(fetch).toHaveBeenLastCalledWith("/api/agent/agentic/grants?project_id=project%2042", expect.anything());
  expect(view.queryByText("Approve once")).toBeNull();
  const revoke = view.getByRole("button", { name: /Revoke cae.solve/ });
  fireEvent.click(revoke);
  await waitFor(() => expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ title: "Revoke failed" })));
  fireEvent.click(revoke);
  expect(fetch).toHaveBeenCalledWith("/api/agent/agentic/grants/g1/revoke", expect.objectContaining({
    method: "POST", body: JSON.stringify({ project_id: "project 42" }),
  }));
  await waitFor(() => expect(view.queryByText("Revoke")).toBeNull());
});

test("adjustment keeps the current tool and a rejected scope can still be approved once or denied", async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ grants: [] }))
    .mockResolvedValueOnce(new Response("invalid scope", { status: 400 }))
    .mockResolvedValueOnce(new Response("retry", { status: 503 }))
    .mockResolvedValueOnce(Response.json({ approved: false }));
  vi.stubGlobal("fetch", fetch);
  const view = render(<ApprovalWorkbench />);
  fireEvent.click(view.getByText("Adjust tools and call limit"));
  expect((view.getByLabelText("cae.solve") as HTMLInputElement).disabled).toBe(true);
  fireEvent.click(view.getByLabelText("cae.mesh"));
  fireEvent.change(view.getByLabelText("Total tool calls"), { target: { value: "8" } });
  fireEvent.click(view.getByText(/Allow up to 8/));
  await waitFor(() => expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ detail: "invalid scope" })));
  fireEvent.click(view.getByText("Approve once"));
  await waitFor(() => expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ detail: "retry" })));
  fireEvent.click(view.getByText("Deny"));
  await waitFor(() => expect(view.queryByText("Deny")).toBeNull());
  expect(fetch.mock.calls.slice(1).map(([, init]) => JSON.parse(init.body))).toEqual([
    { approved: true, scope: { tools: ["cae.solve"], max_calls: 8 } },
    { approved: true }, { approved: false },
  ]);
});

test("active workbench shell is MCP-first and does not render embedded chat", () => {
  expect(!appChrome.includes("ChatPanel")).toBe(true);
  expect(!appChrome.includes("chat-pane")).toBe(true);
  expect(!workbenchApp.includes("useAgentRuns")).toBe(true);
  expect(!workbenchApp.includes("DEFAULT_CHAT_CONNECTIONS")).toBe(true);
  expect(!projectSwitcher.includes("chatSessions")).toBe(true);
});

test("embedded VS Code workbench omits the project switcher", () => {
  // Embed mode: top bar absent, main area gets embed-main class
  window.history.replaceState({}, "", "/?embed=vscode");
  const { container: embedContainer } = render(<AppChrome app={createMockApp()} />);
  expect(embedContainer.querySelector('[data-testid="project-switcher"]')).toBeNull();
  const embedMain = embedContainer.querySelector(".app-main");
  expect(embedMain?.classList.contains("embed-main")).toBe(true);

  // Normal mode: top bar present, main area does NOT get embed-main class
  window.history.replaceState({}, "", "/");
  const { container: normalContainer } = render(<AppChrome app={createMockApp()} />);
  expect(normalContainer.querySelector('[data-testid="project-switcher"]')).not.toBeNull();
  expect(normalContainer.querySelector(".embed-main")).toBeNull();
});

test("topbar report button opens the read-only engineering report", () => {
  const open = vi.spyOn(window, "open").mockImplementation(() => null);
  const { container } = render(<AppChrome app={createMockApp({
    selectedId: "project 42",
    selectedProject: {
      id: "project 42",
      name: "Bracket",
      status: "ready",
      created_at: "2026-06-25T10:00:00Z",
      updated_at: "2026-06-25T10:00:00Z",
    },
  })} />);

  const button = container.querySelector('button[title^="Report"]') as HTMLButtonElement | null;
  expect(button).not.toBeNull();
  expect(button?.disabled).toBe(false);
  fireEvent.click(button!);
  expect(open).toHaveBeenCalledWith("/api/projects/project%2042/report", "_blank", "noopener,noreferrer");
});

test("a waiting approval shows in the top bar and stays visible with the side panel closed", () => {
  const { container, getByRole, queryByTestId } = render(<AppChrome app={createMockApp({
    selectedId: "project 42",
    selectedProject: {
      id: "project 42",
      name: "Bracket",
      status: "ready",
      created_at: "2026-06-25T10:00:00Z",
      updated_at: "2026-06-25T10:00:00Z",
    },
    pendingApprovals: [
      {
        permissionId: "perm-1",
        toolName: "run_solver",
        projectId: "project 42",
        explanation: "Needs review",
        codePreview: null,
      },
    ],
  })} />);

  fireEvent.click(getByRole("button", { name: "Side panel" }));
  expect(queryByTestId("inspector")).toBeNull();
  expect(getByRole("button", { name: "Approve" })).toBeTruthy();
  expect(getByRole("button", { name: "Deny" })).toBeTruthy();
  const context = container.querySelector('[aria-label="Workbench project status"]');
  expect(context).not.toBeNull();
  expect(context?.textContent).toContain("Approvals");
  expect(context?.textContent).toContain("1 waiting");
});

test("topbar packet button exports a review support packet", async () => {
  const exportSpy = vi.spyOn(api, "exportReviewSupportPacket").mockResolvedValue({
    ok: true,
    packet_id: "packet_001",
    markdown_path: "reports/review_support/packet_001.md",
    manifest_path: "reports/review_support/packet_001.json",
    preview_markdown: null,
    sections: [],
    warnings: [],
    errors: [],
    claim_advancement: "none",
    claim_boundary: "review support only",
  });
  const setNotice = vi.fn();
  const refreshGeometry = vi.fn();
  const { container } = render(<AppChrome app={createMockApp({
    selectedId: "project 42",
    selectedProject: {
      id: "project 42",
      name: "Bracket",
      status: "ready",
      created_at: "2026-06-25T10:00:00Z",
      updated_at: "2026-06-25T10:00:00Z",
    },
    setNotice,
    refreshGeometry,
  })} />);

  fireEvent.click(container.querySelector('button[title="Export files"]')!);
  const button = container.querySelector('button[title^="Evidence packet"]') as HTMLButtonElement | null;
  expect(button).not.toBeNull();
  expect(button?.disabled).toBe(false);
  fireEvent.click(button!);

  await waitFor(() => {
    expect(exportSpy).toHaveBeenCalledWith("project 42", { include_preview_markdown: true });
  });
  expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({
    tone: "success",
    title: "Review packet exported",
  }));
  expect(refreshGeometry).toHaveBeenCalled();
});

test("Export downloads the current STEP model", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("ISO-10303-21;"));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:model");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const { getByText } = render(<ExportMenu projectId="p 1" packetBusy={false} onEvidencePacket={() => {}} setNotice={vi.fn()} />);
  fireEvent.click(getByText("Export"));
  fireEvent.click(getByText("Model (STEP)"));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/api/projects/p%201/model.step"));
  expect(click.mock.contexts[0]).toMatchObject({ download: "p 1-model.step", href: "blob:model" });
});

test("Export downloads the parts list as an Excel file", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("xlsx"));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:list");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const { getByText } = render(<ExportMenu projectId="p1" packetBusy={false} onEvidencePacket={() => {}} setNotice={vi.fn()} />);
  fireEvent.click(getByText("Export"));
  fireEvent.click(getByText("Parts list (Excel)"));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/api/projects/p1/bom?format=xlsx"));
  expect(click.mock.contexts[0]).toMatchObject({ download: "p1-parts-list.xlsx" });
});

test("Export offers analysis files for other software only when results exist", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("zip"));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:zip");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const props = { projectId: "p 1", packetBusy: false, onEvidencePacket: () => {}, setNotice: vi.fn() };
  const { getByText, queryByText, rerender } = render(<ExportMenu {...props} />);
  fireEvent.click(getByText("Export"));
  expect(getByText("CAD program")).toBeTruthy();
  expect(queryByText("Abaqus")).toBeNull();
  rerender(<ExportMenu {...props} hasResults />);
  fireEvent.click(getByText("Abaqus"));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/api/projects/p%201/handoff-abaqus.zip"));
});

test("Export offers a STEP change list only for both files in the selected project", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("zip"));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:zip");
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const app = createMockApp({ selectedId: "p 1" });
  const project = { id: "p 1", name: "Part", status: "ready", created_at: "", updated_at: "" };
  const source = "geometry/source.step";
  const generated = "geometry/generated.step";
  const label = "STEP + change list (ZIP)";
  const view = render(<AppChrome app={app} />);
  fireEvent.click(view.getByText("Export"));
  expect(view.queryByText(label)).toBeNull();
  for (const members of [[source], [generated]]) {
    view.rerender(<AppChrome app={{ ...app, summary: { project, members } }} />);
    expect(view.queryByText(label)).toBeNull();
  }
  const members = [source, generated];
  view.rerender(<AppChrome app={{ ...app, summary: { project: { ...project, id: "old" }, members } }} />);
  expect(view.queryByText(label)).toBeNull();
  view.rerender(<AppChrome app={{ ...app, summary: { project, members } }} />);
  expect(view.getByText("Model (STEP)")).toBeTruthy();
  fireEvent.click(view.getByText(label));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/api/projects/p%201/model.zip"));
  expect(click.mock.contexts[0]).toMatchObject({ download: "p 1-model.zip", href: "blob:zip" });
});

test("a drawing that cannot be made says why", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(
    JSON.stringify({ detail: "The project has no STEP geometry to draw." }), { status: 422 }));
  const setNotice = vi.fn();
  const { getByText } = render(<ExportMenu projectId="p 1" packetBusy={false} onEvidencePacket={() => {}} setNotice={setNotice} />);
  fireEvent.click(getByText("Export"));
  fireEvent.click(getByText("Drawing (PDF)"));
  await waitFor(() => expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({
    tone: "error", detail: "The project has no STEP geometry to draw." })));
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining("/api/projects/p%201/drawing.pdf"));
});

beforeEach(() => {
  // Reset URL between tests so embed state is deterministic
  window.history.replaceState({}, "", "/");
  vi.restoreAllMocks();
});
