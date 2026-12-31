import type { ArtifactResponse, AutopilotRunState, CaeSetupOverlayResponse, CreateParametricEditProposalRequest, CritiqueResponse, EditableParametersResponse, EditDiffResponse, GeometryReportResponse, MeshConvergenceReportResponse, MeshDiagnosticsResponse, MeshPreviewResponse, ParametricEditProposal, SimulationReadinessResponse, SizingSweepReportResponse, ToleranceStackupReportResponse, LLMConfig, ProjectRecord, ProjectSummary, ReviewSupportPacketResponse, RunComparison, RuntimeConfig, RuntimeConfigSnapshot, RuntimeRun, RuntimeRunSummary, SharedSelection, SolverFieldDescriptor, UndoResponse, ValueDemoCheckResponse, WorkflowStep } from "./types";

import type { Material, MaterialComparison } from "./types/materials";
import type { BOMData } from "./types/bom";
import type { InsertResult, StandardPartCategory, StandardPartSpec } from "./types/standards";
import type { AgentActivityEvent } from "./appUtils";
import type { ApprovalScope, ActiveGrant } from "./app/pendingApprovals";
import { resolveApiBase } from "./apiBase";
import { loadProjectSummary } from "./loadProjectSummary";

// Production serves the SPA and API from the same backend origin. Keep the
// explicit override for the Vite dev server and split deployments.
const API = resolveApiBase(import.meta.env.VITE_API_BASE);

export type PersistedChatMessage = {
  id: number;
  session_id?: string | null;
  project_id: string;
  role: string;
  content: string;
  mode?: string | null;
  created_at: string;
  extra?: Record<string, unknown> | null;
};

export type ChatSession = {
  id: string;
  project_id: string;
  title: string;
  status: string;
  active_run_id?: string | null;
  approval_mode: "strict" | "balanced" | "manual" | string;
  context_summary_json?: string | null;
  context_summary?: Record<string, unknown> | null;
  context_summary_updated_at?: string | null;
  created_at: string;
  updated_at: string;
};

export type PersistedAgentEvent = {
  id: number;
  event_id: string;
  run_id?: string | null;
  project_id?: string | null;
  session_id?: string | null;
  type: string;
  status?: string | null;
  content?: string | null;
  payload?: Record<string, unknown> | null;
  created_at: string;
};

export type RecentActivityResponse = {
  project_id?: string | null;
  count: number;
  events: AgentActivityEvent[];
  latest_ts?: number | null;
};

export type ProjectFile = "model.step" | "model.zip" | "drawing.pdf" | "drawing.dxf" | "report.pdf"
  | "handoff-cad.zip" | "handoff-abaqus.zip" | "handoff-ansys.zip" | "handoff-nastran.zip";

export type ConversionTarget = "step" | "freecad" | "flat" | "abaqus" | "ansys" | "nastran" | "calculix";
export type ConversionChoice = { fileCase?: number; accepted?: string[]; kFactor?: number };

/** One change, with its triangles packed as base64 32-bit floats. `count` says how often it occurs. */
export type ComparisonChange = { kind: string; values: number[]; count: number; new: string; gone: string };
type ComparedPart = { size_mm: number[]; volume_mm3: number; solids: number; faces: number; same_faces: number };
export type Comparison = {
  status: "completed" | "error";
  code?: string;
  side?: "old" | "new";
  message?: string;
  changes?: ComparisonChange[];
  /** The unchanged surface and the edges of the new part, packed like the changes. */
  same?: string;
  edges?: string;
  /** Set if the new part was brought onto the old one before the comparison. */
  placed?: { turned: boolean; shift_mm: number[] } | null;
  tolerance_mm?: number;
  /** The share of the old surface that is still there. */
  kept?: number;
  scale?: number | null;
  unexplained?: boolean;
  old?: ComparedPart;
  new?: ComparedPart;
  version?: string;
  url?: string;
  folder?: string;
};

/** The answer of `aieng.convert_file`. `download` names the stored result. */
export type Conversion = {
  status: "completed" | "needs_user_input" | "error";
  code?: string;
  message?: string;
  /** What was made. A part that FreeCAD cannot rebuild comes back as STEP. */
  target?: ConversionTarget;
  download?: string;
  files?: string[];
  part?: { solids: number; faces: number; size_mm: number[]; volume_mm3: number };
  neighbours?: { touching: number };
  sheet?: { thickness_mm: number; size_mm: number[]; bends: number; k_factor: number; cut_length_mm: number };
  checks?: { check: string; value: number | number[] }[];
  warnings?: string[];
  notes?: string[];
  /** Where the loads and supports act on the mesh of the source file. */
  surface_checks?: string[];
  not_carried?: string[];
  not_read?: string[];
  problems?: string[];
  file_case?: number;
  cases?: { id: number; title: string }[];
  url?: string;
  version?: string;
  folder?: string;
};

async function request<T>(path: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const timeoutMs = init?.timeoutMs ?? 30000;
  const timeoutController = new AbortController();
  const timer = setTimeout(() => timeoutController.abort(), timeoutMs);

  let signal: AbortSignal = timeoutController.signal;
  const externalSignal = init?.signal;
  const onExternalAbort = () => timeoutController.abort();

  if (externalSignal) {
    if (externalSignal.aborted) {
      clearTimeout(timer);
      throw new Error("Request aborted");
    }
    externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }

  try {
    const response = await fetch(`${API}${path}`, {
      headers: {
        ...(init?.headers ?? {}),
      },
      ...init,
      signal,
    });

    if (!response.ok) {
      const text = await response.text();
      throw new Error(text || `HTTP ${response.status}`);
    }

    return response.json() as Promise<T>;
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      if (externalSignal?.aborted) {
        throw new Error("Request aborted");
      }
      throw new Error(`Request timed out after ${timeoutMs / 1000}s`);
    }
    throw err;
  } finally {
    clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export const api = {
  base: API,
  runtime: () => request<RuntimeConfigSnapshot>("/api/runtime"),
  updateRuntimeConfig: (payload: RuntimeConfig) =>
    request<RuntimeConfigSnapshot>("/api/runtime-config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  testRuntimeConfig: (payload: RuntimeConfig) =>
    request<RuntimeConfigSnapshot>("/api/runtime-config/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  getSettings: (signal?: AbortSignal) => request<Record<string, unknown>>("/api/settings", { signal }),
  getSetting: (key: string, signal?: AbortSignal) =>
    request<{ key: string; value: unknown }>(`/api/settings/${encodeURIComponent(key)}`, { signal }),
  updateSetting: (key: string, value: unknown) =>
    request<{ key: string; value: unknown; updated_at: string }>(`/api/settings/${encodeURIComponent(key)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value }),
    }),
  deleteSetting: (key: string) =>
    request<{ deleted: boolean; key: string }>(`/api/settings/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }),
  testLlmProvider: (config: LLMConfig, apiKey: string, verifyConnection: boolean) =>
    request<{
      config_ready: boolean;
      connection_verified: boolean;
      provider: string;
      model: string;
      base_url?: string | null;
      api_key_present: boolean;
      error_message: string | null;
    }>("/api/llm/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ llm_config: config, api_key: apiKey, verify_connection: verifyConnection }),
    }),
  getAutopilotRun: (runId: string, signal?: AbortSignal) =>
    request<AutopilotRunState>(`/api/agent/autopilot/runs/${runId}`, { signal }),
  // Approach A: resolve a gated-tool approval for an agentic Claude session.
  resolveAgenticPermission: (permissionId: string, approved: boolean, message?: string, scope?: ApprovalScope) =>
    request<{ status: string; approved: boolean; decision: Record<string, unknown> }>(
      `/api/agent/agentic/permission/${permissionId}/resolve`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approved, message: message || undefined, scope: approved ? scope : undefined }),
        timeoutMs: 60000,
      },
    ),
  listAgenticGrants: (projectId: string, signal: AbortSignal) =>
    request<{ grants: ActiveGrant[] }>(`/api/agent/agentic/grants?project_id=${encodeURIComponent(projectId)}`, { signal }),
  revokeAgenticGrant: (id: string, projectId: string) =>
    request<{ ok: true }>(`/api/agent/agentic/grants/${encodeURIComponent(id)}/revoke`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: projectId }),
    }),
  listProjects: (signal?: AbortSignal) => request<ProjectRecord[]>("/api/projects", { signal }),
  createProject: (name: string, signal?: AbortSignal) =>
    request<ProjectRecord>("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
      signal,
    }),
  // The full summary can take longer than the default timeout on large results.
  getProject: (projectId: string, signal?: AbortSignal) =>
    loadProjectSummary(projectId, <T>(path: string) => request<T>(path, { signal, timeoutMs: 120_000 })),
  deleteProject: (projectId: string) =>
    request<{ deleted: boolean; project_id: string; chat_rows_removed: number }>(
      `/api/projects/${projectId}`,
      { method: "DELETE" },
    ),
  getEditableParameters: (projectId: string, signal?: AbortSignal) =>
    request<EditableParametersResponse>(`/api/projects/${projectId}/editable-parameters`, { signal }),
  createParametricEditProposal: (projectId: string, payload: CreateParametricEditProposalRequest) =>
    request<ParametricEditProposal>(`/api/projects/${projectId}/parametric-edit-proposals`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  applyParametricEditProposal: (projectId: string, proposalId: string, confirmScopeRisk?: boolean) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/parametric-edit-proposals/${proposalId}/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirmScopeRisk }),
    }),
  getGeometryReport: (projectId: string, signal?: AbortSignal) =>
    request<GeometryReportResponse>(`/api/projects/${projectId}/geometry-report`, { signal }),
  getCaeSetupOverlay: (projectId: string, signal?: AbortSignal) =>
    request<CaeSetupOverlayResponse>(`/api/projects/${projectId}/cae-setup-overlay`, { signal }),
  getMeshPreview: (projectId: string, signal?: AbortSignal) =>
    request<MeshPreviewResponse>(`/api/projects/${projectId}/mesh-preview`, { signal }),
  getMeshDiagnostics: (projectId: string, signal?: AbortSignal) =>
    request<MeshDiagnosticsResponse>(`/api/projects/${projectId}/mesh-diagnostics`, { signal }),
  getEditDiff: (projectId: string, signal?: AbortSignal) =>
    request<EditDiffResponse>(`/api/projects/${projectId}/edit-diff`, { signal }),
  undo: (projectId: string, expectedRevisionId: string, redo: boolean) =>
    request<UndoResponse>(`/api/projects/${encodeURIComponent(projectId)}/undo`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_revision_id: expectedRevisionId, redo }),
      timeoutMs: 120000,
    }),
  putViewing: (projectId: string) =>
    request<unknown>(`/api/workbench/viewing/${encodeURIComponent(projectId)}`, { method: "PUT" }),
  getSelection: (projectId: string, signal?: AbortSignal) =>
    request<import("./types").SelectionSnapshot>(`/api/projects/${encodeURIComponent(projectId)}/selection`, { signal }),
  putSelection: (projectId: string, selection: SharedSelection, signal?: AbortSignal) =>
    request<unknown>(`/api/projects/${encodeURIComponent(projectId)}/selection`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(selection),
      signal,
    }),
  getProjectCritique: (projectId: string, signal?: AbortSignal) =>
    request<CritiqueResponse>(`/api/projects/${projectId}/critique`, { signal }),
  getSimulationReadiness: (projectId: string, signal?: AbortSignal) =>
    request<SimulationReadinessResponse>(`/api/projects/${projectId}/simulation-readiness`, { signal }),
  getValueDemoCheck: (projectId: string, signal?: AbortSignal) =>
    request<ValueDemoCheckResponse>(`/api/projects/${projectId}/value-demo-check`, { signal }),
  getSizingSweepReport: (projectId: string, signal?: AbortSignal) =>
    request<SizingSweepReportResponse>(`/api/projects/${projectId}/sizing-sweep-report`, { signal }),
  getMeshConvergenceReport: (projectId: string, signal?: AbortSignal) =>
    request<MeshConvergenceReportResponse>(`/api/projects/${projectId}/mesh-convergence-report`, { signal }),
  getToleranceStackupReport: (projectId: string, signal?: AbortSignal) =>
    request<ToleranceStackupReportResponse>(`/api/projects/${projectId}/tolerance-stackup-report`, { signal }),
  getDesignStudySummary: (projectId: string, signal?: AbortSignal) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/design-study/summary`, { signal }),
  runDesignStudyCandidates: (
    projectId: string,
    payload: { candidate_ids?: string[]; compile?: boolean; max_candidates?: number } = {},
  ) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/design-study/run-candidates`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      timeoutMs: 120000,
    }),
  exportReviewSupportPacket: (projectId: string, payload: { packet_id?: string; include_preview_markdown?: boolean } = {}) =>
    request<ReviewSupportPacketResponse>(`/api/projects/${projectId}/review-support-packet/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  convertFile: (file: File, target: ConversionTarget, choice: ConversionChoice, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("file", file);
    form.append("target", target);
    if (choice.fileCase !== undefined) form.append("file_case", String(choice.fileCase));
    if (choice.kFactor !== undefined) form.append("k_factor", String(choice.kFactor));
    form.append("accept_not_read", JSON.stringify(choice.accepted ?? []));
    // Large files take minutes: they are read, written and read back.
    return request<Conversion>("/api/conversions", { method: "POST", body: form, signal, timeoutMs: 900000 });
  },
  compareFiles: (old: File, next: File, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("old", old);
    form.append("new", next);
    return request<Comparison>("/api/comparisons", { method: "POST", body: form, signal, timeoutMs: 900000 });
  },
  convertedStep: async (download: string, name: string) => {
    const response = await fetch(`${API}/api/conversions/${download}/model.step`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return new File([await response.blob()], name);
  },
  conversionUrl: (download: string) => `${API}/api/conversions/${download}.zip`,
  uploadFile: async (projectId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<ProjectRecord>(`/api/projects/${projectId}/upload`, {
      method: "POST",
      body: form,
    });
  },
  importAieng: (projectId: string) => request(`/api/projects/${projectId}/import-aieng`, { method: "POST" }),
  validate: (projectId: string) => request(`/api/projects/${projectId}/validate`, { method: "POST" }),
  convert: (projectId: string) => request(`/api/projects/${projectId}/convert`, { method: "POST" }),
  getFieldDescriptor: (projectId: string, fieldName: string, loadCaseId?: string | null) =>
    request<SolverFieldDescriptor>(
      `/api/projects/${projectId}/fields/${fieldName}${loadCaseId ? `?load_case_id=${encodeURIComponent(loadCaseId)}` : ""}`,
    ),
  listRuns: () => request<RuntimeRunSummary[]>("/api/runtime/runs"),
  startRun: (message: string, projectId?: string | null, toolInput?: Record<string, unknown> | null, extras?: { workflow_id?: string; steps?: WorkflowStep[]; llm_config?: LLMConfig }) =>
    request<RuntimeRun>("/api/runtime/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        project_id: projectId ?? null,
        ...(toolInput ? { tool_input: toolInput } : {}),
        ...(extras?.workflow_id ? { workflow_id: extras.workflow_id } : {}),
        ...(extras?.steps ? { steps: extras.steps } : {}),
        ...(extras?.llm_config ? { llm_config: extras.llm_config } : {}),
      }),
    }),
  getRun: (runId: string) => request<RuntimeRun>(`/api/runtime/runs/${runId}`),
  getRecentActivity: (projectId?: string | null, limit = 50, sinceTs?: number | null) => {
    const params = new URLSearchParams();
    if (projectId) params.set("project_id", projectId);
    params.set("limit", String(limit));
    if (typeof sinceTs === "number" && Number.isFinite(sinceTs)) params.set("since_ts", String(sinceTs));
    return request<RecentActivityResponse>(`/api/agent-activity/recent?${params.toString()}`);
  },
  // Approval executes the pending step in this request, and a solve can take many minutes.
  approveRun: (runId: string) =>
    request<RuntimeRun>(`/api/runtime/runs/${runId}/approve`, { method: "POST", timeoutMs: 3_600_000 }),
  rejectRun: (runId: string) =>
    request<RuntimeRun>(`/api/runtime/runs/${runId}/reject`, { method: "POST" }),
  pickFace: (projectId: string, x: number, y: number, z: number) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/brep/pick-face`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ x, y, z }),
    }),
  getBrepGraph: (projectId: string, signal?: AbortSignal) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/brep-graph`, { signal }),
  buildBrepGraph: (projectId: string, signal?: AbortSignal) =>
    request<Record<string, unknown>>(`/api/projects/${projectId}/brep-graph/build`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      signal,
    }),
  compareRuns: (projectId: string, baselineRun: string, currentRun: string, signal?: AbortSignal) =>
    request<RunComparison>("/api/agent/invoke-tool", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tool: "cae.compare_runs",
        input: { project_id: projectId, baseline_run: baselineRun, current_run: currentRun },
      }),
      signal,
    }),
  listTools: () => request<Array<{ name: string; read_only: boolean }>>("/api/runtime/tools"),
  getProjectArtifact: (projectId: string, path: string, signal?: AbortSignal) =>
    request<ArtifactResponse>(`/api/projects/${projectId}/artifact?path=${encodeURIComponent(path)}`, { signal }),
  listMaterials: (category?: string, query?: string) => {
    const params = new URLSearchParams();
    if (category) params.append("category", category);
    if (query) params.append("query", query);
    const qs = params.toString();
    return request<Material[]>(`/api/materials${qs ? `?${qs}` : ""}`);
  },
  compareMaterials: (names: string[]) =>
    request<MaterialComparison>("/api/materials/compare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ names }),
    }),

  // ── Standard Parts ─────────────────────────────────────────────────────────
  listStandardParts: (category?: string) =>
    request<StandardPartCategory[]>(
      `/api/standards/parts${category ? `?category=${encodeURIComponent(category)}` : ""}`,
    ),
  getStandardPartSpecs: (partType: string, presetName?: string) =>
    request<StandardPartSpec>(
      `/api/standards/parts/${encodeURIComponent(partType)}/specs${presetName ? `?preset=${encodeURIComponent(presetName)}` : ""}`,
    ),
  insertStandardPart: (projectId: string, partType: string, params: object) =>
    request<InsertResult>(`/api/projects/${projectId}/standards/insert`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ part_type: partType, parameters: params }),
    }),

  // ── BOM ────────────────────────────────────────────────────────────────────
  generateBOM: (projectId: string, format?: string) =>
    request<BOMData>(`/api/projects/${projectId}/bom${format ? `?format=${encodeURIComponent(format)}` : ""}`),
  exportBOM: async (projectId: string, format: "csv" | "json" | "xlsx") => {
    const response = await fetch(`${API}/api/projects/${projectId}/bom?format=${encodeURIComponent(format)}`);
    if (!response.ok) {
      const text = await response.text();
      throw new Error(text || `HTTP ${response.status}`);
    }
    return response.blob();
  },
  /** Made from the current model on request; the server's own words say why when it cannot be. */
  projectFile: async (projectId: string, file: ProjectFile) => {
    const response = await fetch(`${API}/api/projects/${encodeURIComponent(projectId)}/${file}`);
    if (!response.ok) {
      const body = await response.json().catch(() => null) as { detail?: string } | null;
      throw new Error(body?.detail || `HTTP ${response.status}`);
    }
    return response.blob();
  },
  projectReportUrl: (projectId: string) => `${API}/api/projects/${encodeURIComponent(projectId)}/report`,
};
