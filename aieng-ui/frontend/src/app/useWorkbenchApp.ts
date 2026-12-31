import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";

import type { ChatHistoryItem, Notice, PickedFace } from "../appTypes";
import { humanizeApiError } from "./apiError";

import { api } from "../api";
import { STUDY_PATH, useExternalStudy } from "./useExternalStudy";
import { staleResult } from "./verdicts";
import { canonicalResultField, hasVtuScalars } from "../components/viewer/resultFields";
import {
  projectViewerUrl,
  resolveAssetFormat,
  withAssetVersion,
  type AgentActivityEvent,
} from "../appUtils";
import type {
  DesignReview,
  FieldOverlayConfig,
  RuntimeConfigSnapshot,
  SolverFieldDescriptor,
  ViewAxes,
  WorkflowStep,
} from "../types";
import { useAgentActivityStream } from "./useAgentActivityStream";
import { requestedProjectId } from "./embed";
import { useOnScreen } from "./useOnScreen";
import { setupFromSummary } from "./modelTree";
import { useFieldRegions } from "./useFieldRegions";
import { runOutcome, toolTitle, withRuns } from "./runFeed";
import { useRunFeed } from "./useRunFeed";
import { useEngineeringActions } from "./useEngineeringActions";
import { useGeometryPointers } from "./useGeometryPointers";
import { useRuntimeSettings } from "./useRuntimeSettings";
import { useProjectState } from "./useProjectState";
import { useSettingsUI } from "./useSettingsUI";
import { useApprovalState } from "./useApprovalState";
import { useOptimizationStudy } from "./useOptimizationStudy";
import { useEditDiff } from "./useEditDiff";
import { useModelHistory } from "./useModelHistory";
import { useSharedSelection } from "./useSharedSelection";
import { useSizingSweepReport } from "./useSizingSweepReport";
import { useMeshConvergenceReport } from "./useMeshConvergenceReport";
import { useToleranceStackupReport } from "./useToleranceStackupReport";
import { useCaeSetupOverlay } from "./useCaeSetupOverlay";
import { useProjectTimeline } from "./useProjectTimeline";
import { useMeshDiagnostics } from "./useMeshDiagnostics";
import { useEditableParameters } from "./useEditableParameters";
import { useProjectCritique } from "./useProjectCritique";

export function useWorkbenchApp() {
  const {
    projects,
    refreshFromActivity,
    modelEpoch,
    solverRevision,
    selectedId,
    summary,
    setSummary,
    busy,
    setBusy,
    notice,
    setNotice,
    selectedProject,
    refreshProjects,
  } = useProjectState();

  const {
    settingsOpen,
    setSettingsOpen,
    sidebarCollapsed,
    setSidebarCollapsed,
  } = useSettingsUI();

  const {
    pendingApprovals,
    grants,
    grantsStale,
    revokeGrant,
    handleAgentEvent,
    resolveApproval,
  } = useApprovalState({ setNotice, projectId: selectedId });


  const runtimeSettings = useRuntimeSettings({ setSummary });
  const {
    runtime,
    runtimeDraft,
    runtimeNotice,
    runtimeBusy,
    llmConfig,
    llmReady,
    apiKey,
    apiKeyHydrated,
    runtimeReady,
    runtimeProvider,
    setRuntimeNotice,
    applyRuntimeSnapshot,
    updateApiKey,
    updateRuntimeDraft,
    restoreRuntimeDefaults,
    runRuntimeTask,
    updateLlmConfig,
    handleLlmTestResult,
    applyLlmProviderPreset,
    restoreDefaultLlmConfig,
  } = runtimeSettings;
  const {
    cadPreviewUrl,
    cadPreviewFormat,
    cadGenerationProgress,
    setCadGenerationProgress,
    refreshViewerAsset,
    resetProjectDerivedState,
  } = useEngineeringActions();
  const modelId = modelEpoch === null ? null : selectedId;
  const modelKey = `${modelId}:${modelEpoch}`;
  const versionForModel = (version?: string | null) => modelEpoch ? `${version}:${modelEpoch}` : version ?? null;
  const geometryVersion = versionForModel(selectedProject?.updated_at);
  const {
    selection,
    select: selectItem,
    clearSelection: clearItems,
    highlightedFaceIds,
    brepSnapshot,
    pointerContextValue,
    checkedModel,
    restoreSelection,
    selectionTouched,
  } = useGeometryPointers({
    selectedId: modelId,
    modelKey,
    geometryVersion,
    setNotice,
  });

  const [timelineRefreshKey, setTimelineRefreshKey] = useState(0);

  const [reviewRevision, setReviewRevision] = useState(0);
  const { optimizationStudy, optimizationConvergence, editComparison } = useOptimizationStudy({
    selectedId, geometryVersion, reviewRevision,
  });
  const { editDiff, revision } = useEditDiff({ selectedId: modelId, geometryVersion });
  const { shownChange, dismissChange, step: stepHistory, stepping } = useModelHistory({
    revision, setNotice, refresh: refreshFromActivity,
  });
  // Picking something means the user has moved on from the last change.
  const select = useCallback((item: PickedFace, additive = false) => {
    dismissChange();
    selectItem(item, additive);
  }, [dismissChange, selectItem]);
  const clearSelection = useCallback(() => {
    dismissChange();
    clearItems();
  }, [dismissChange, clearItems]);
  const [viewAxes, setViewAxes] = useState<ViewAxes | null>(null);
  useEffect(() => setViewAxes(null), [modelKey]);
  const { sizingSweepReport } = useSizingSweepReport({ selectedId, geometryVersion });
  const { meshConvergenceReport } = useMeshConvergenceReport({ selectedId, geometryVersion });
  const { toleranceStackupReport } = useToleranceStackupReport({ selectedId, geometryVersion });
  const { caeSetupOverlay: savedSetupOverlay } = useCaeSetupOverlay({ selectedId, geometryVersion, solverRevision });
  const { projectTimeline, runs } = useProjectTimeline({ selectedId, geometryVersion, refreshKey: timelineRefreshKey });
  const { meshDiagnostics } = useMeshDiagnostics({ selectedId, geometryVersion });
  const { editableParameters } = useEditableParameters({ selectedId, geometryVersion });
  const { critiqueFindings, critiqueCredibility, standardFastenerPlan } = useProjectCritique({
    selectedId,
    geometryVersion,
  });
  // A solve changes results without changing the geometry timestamp.
  const dataVersion = `${geometryVersion}:${solverRevision}`;
  const { fieldRegions } = useFieldRegions({ selectedId, geometryVersion: dataVersion });
  const { feed: activityFeed, readOnlyTools, onFeedEvent } = useRunFeed(selectedId);
  const feed = useMemo(() => withRuns(activityFeed, runs), [activityFeed, runs]);
  const caeSetupOverlay = useMemo(
    () => savedSetupOverlay ?? setupFromSummary(summary?.cae, brepSnapshot),
    [savedSetupOverlay, summary?.cae, brepSnapshot],
  );

  const fallbackViewerUrl = useMemo(() => projectViewerUrl(selectedProject), [selectedProject]);
  // Match cad-preview: embedded GLB, then STL. Only an unedited import
  // can fall back to a GLB made from the original STEP.
  const members = summary?.project.id === modelId && !summary.viewer_url ? summary.members : [];
  const restoredStep = summary?.project.status === "converted" &&
    members.includes("geometry/source.step") && members.includes("geometry/normalized.step") &&
    !members.includes("geometry/source.py") && !members.includes("geometry/generated.step");
  const packageFormat = members.includes("geometry/preview.glb") ? "glb"
    : members.includes("geometry/preview.stl") ? "stl" : restoredStep ? "glb" : null;
  const rawViewerUrl = packageFormat ? `/api/projects/${modelId}/cad-preview`
    : cadPreviewUrl ?? summary?.viewer_url ?? fallbackViewerUrl;
  const viewerVersion = versionForModel(summary?.project?.updated_at ?? selectedProject?.updated_at);
  const effectiveViewerUrl = useMemo(
    () => modelId ? withAssetVersion(rawViewerUrl, viewerVersion) : null,
    [modelId, rawViewerUrl, viewerVersion],
  );
  const summaryViewerFormat = typeof summary?.viewer?.asset_format === "string" ? summary.viewer.asset_format : null;
  const effectiveViewerFormat = packageFormat ??
    (cadPreviewUrl ? cadPreviewFormat : null) ?? resolveAssetFormat(rawViewerUrl, summaryViewerFormat ?? selectedProject?.web_asset_format ?? null);

  const {
    liveSyncStatus,
    liveSyncDetail,
    liveSyncLastEventAt,
    selectionVersion,
    proposal,
    dismissProposal,
  } = useAgentActivityStream({
    selectedId,
    projectVersion: selectedProject?.updated_at,
    geometryVersion,
    activeSessionId: null,
    activeRunId: null,
    agentBusy: false,
    cadGenerationProgress,
    refreshProjects: (projectId, event) => {
      // Package writes (including solver results) can invalidate the review fingerprint.
      if (selectedId && projectId === selectedId && event?.type === "project_changed") {
        setReviewRevision(value => value + 1);
      }
      return refreshFromActivity(projectId, event);
    },
    refreshViewerAsset,
    stopAutopilotPoll: () => undefined,
    onAutopilotRunUpdate: () => undefined,
    onChatMessage: () => undefined,
    onChatSessionChange: () => undefined,
    onChatSessionDelete: () => undefined,
    onAgentEvent: (event) => {
      handleAgentEvent(event);
      onFeedEvent(event);
      // The backend announces project_changed for a solver step, but not for these.
      if (selectedId && event.project_id === selectedId && event.type === "tool_completed") {
        const tool: string | null = event.tool === "cae.run_simulation_pipeline" ? "cae.run_solver"
          : ["cae.setup_static", "cae.apply_setup_patch", "cae.apply_load_case", "cae.generate_mesh"].includes(String(event.tool)) ? String(event.tool)
          : null;
        if (tool) void refreshFromActivity(selectedId, { type: "project_changed", tool, status: "completed" });
      }
      // Saving the review sidecar doesn't change the project timestamp.
      if (selectedId && event.project_id === selectedId && event.type === "tool_completed"
          && event.tool === "opt.sizing_sweep" && event.status === "ok") {
        setReviewRevision(value => value + 1);
      }
    },
    onShowProject: (projectId) => void refreshProjects(projectId, runtime),
    onBuiltElsewhere: (projectId) => void offerProject(projectId),
    setAgentBusy: (() => undefined) as Dispatch<SetStateAction<boolean>>,
    setNotice,
    setChatHistory: (() => undefined) as Dispatch<SetStateAction<ChatHistoryItem[]>>,
    setCadGenerationProgress,
    clearStreamingState: () => undefined,
  });

  useOnScreen(selectedId);
  const offered = useRef<string | null>(null);
  async function offerProject(projectId: string) {
    // Nothing to look at here, so follow the agent; otherwise leave the user's view alone.
    const loaded = !selectedId || summary?.project.id === selectedId;
    if (loaded && !effectiveViewerUrl) return refreshProjects(projectId, runtime);
    if (offered.current === projectId) return;
    offered.current = projectId;
    const project = (await api.listProjects().catch(() => [])).find((item) => item.id === projectId);
    setNotice({
      tone: "info",
      title: "Your agent built a model in another project",
      detail: project?.name ?? "",
      action: { label: "Show it", run: () => void refreshProjects(projectId, runtime) },
    });
  }

  const selectionReady = !!checkedModel && revision?.projectId === selectedId && revision.version === geometryVersion
    && checkedModel.geometryId === revision.geometryId && checkedModel.revisionId === revision.revisionId;
  const selectionShared = useSharedSelection({
    revision, selection, view: viewAxes, ready: selectionReady, touched: selectionTouched,
    restoreSelection, brepSnapshot, selectionVersion,
  });

  useEffect(() => {
    if (!runtimeNotice) return;
    const timer = window.setTimeout(() => setRuntimeNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [runtimeNotice]);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      const runtimeSnapshot = await api.runtime();
      if (cancelled) return;
      applyRuntimeSnapshot(runtimeSnapshot);
      await refreshProjects(null, runtimeSnapshot, requestedProjectId());
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    resetProjectDerivedState();
  }, [modelKey, resetProjectDerivedState]);

  async function runBusyTask(task: () => Promise<void>) {
    setBusy(true);
    try {
      await task();
    } catch (error) {
      setNotice({ tone: "error", title: "Operation failed", detail: humanizeApiError(error) });
    } finally {
      setBusy(false);
    }
  }

  /** Import a file into `intoProjectId`, or as a project of its own. */
  async function runWorkbenchImportFlow(file: File, intoProjectId?: string | null, after: Partial<Notice> = {}) {
    const step = (detail: string) => setNotice({ tone: "info", title: `Importing ${file.name}`, detail, pending: true });
    await runBusyTask(async () => {
      step("Uploading");
      let projectId = intoProjectId;
      if (!projectId) {
        projectId = (await api.createProject(file.name.replace(/\.(step|stp|igs|iges|brep|brp|fcstd|aieng)$/i, "") || "Imported model")).id;
        await refreshProjects(projectId, runtime);
      }
      const isPackageUpload = /\.aieng$/i.test(file.name);
      await api.uploadFile(projectId, file);
      if (!isPackageUpload) {
        step("Reading faces, edges and parts");
        await api.importAieng(projectId);
      }
      step("Preparing the 3D view");
      const preview = await api.convert(projectId) as { status?: string } | null;
      const previewReady = (preview?.status ?? "ok") === "ok";
      await api.validate(projectId);
      await refreshProjects(projectId, runtime);
      setNotice({
        packageUploadId: isPackageUpload ? projectId : undefined,
        tone: previewReady ? "success" : "error",
        title: !previewReady ? "Import failed" : isPackageUpload ? ".aieng package ready" : "STEP import complete",
        detail: previewReady ? "" : "No model could be read from this file",
        ...(previewReady ? after : {}),
      });
    });
  }

  async function runDesignStudyCandidates() {
    if (!selectedId) {
      setNotice({
        tone: "info",
        title: "Select a project first",
        detail: "Choose a project before running design-study candidates.",
      });
      return;
    }

    await runBusyTask(async () => {
      const result = await api.runDesignStudyCandidates(selectedId);
      await refreshProjects(selectedId, runtime);
      const executed = typeof result.executed === "number" ? result.executed : null;
      const succeeded = typeof result.succeeded === "number" ? result.succeeded : null;
      const failed = typeof result.failed === "number" ? result.failed : null;
      const baselineModified = result.baseline_modified === true ? "baseline modified" : "baseline unchanged";
      const detail = [
        executed != null ? `${executed} executed` : null,
        succeeded != null ? `${succeeded} succeeded` : null,
        failed != null ? `${failed} failed` : null,
        baselineModified,
      ].filter(Boolean).join("; ");
      setNotice({
        tone: failed && failed > 0 ? "info" : "success",
        title: "Design-study candidates ran",
        detail: detail || "Candidate patches were executed in derived workspaces; baseline remains unpromoted.",
      });
    });
  }

  async function refreshGeometry() {
    if (!selectedId) return;
    await refreshProjects(selectedId, runtime);
  }

  async function restoreCadSnapshot(snapshotId: string) {
    if (!selectedId) {
      setNotice({
        tone: "info",
        title: "Select a project first",
        detail: "Choose a project before restoring a CAD snapshot.",
      });
      return;
    }
    const confirmed = window.confirm(
      `Restore CAD snapshot ${snapshotId}?\n\nThis starts an approval-gated restore. The current state is not auto-snapshotted before restore.`,
    );
    if (!confirmed) return;

    await requestRun("cad.restore_snapshot", `Restore CAD snapshot ${snapshotId}`, { snapshot_id: snapshotId });
  }

  /** Re-mesh and solve the open project into a new run, after approval. */
  async function requestSolve() {
    await requestRun("cae.run_simulation_pipeline", "Mesh and solve the current model into a new run", {});
  }

  // A run started from this window stops at the tool's own approval step.
  async function requestRun(tool: string, description: string, input: Record<string, unknown>) {
    if (!selectedId) return;
    const steps: WorkflowStep[] = [{
      id: tool,
      kind: "tool",
      tool_name: tool,
      description,
      input: { project_id: selectedId, ...input },
      status: "pending",
      approval_required: true,
    }];
    try {
      const run = await api.startRun(description, selectedId, null, { steps });
      setTimelineRefreshKey((value) => value + 1);
      setNotice(run.status === "awaiting_approval"
        ? null // The approval card itself appears in the side column.
        : { tone: runOutcome(run).ok ? "success" : "error", title: description, detail: runOutcome(run).message });
    } catch (error) {
      setNotice({ tone: "error", title: "Request failed", detail: error instanceof Error ? error.message : String(error) });
    }
  }

  const [runningApprovalId, setRunningApprovalId] = useState<string | null>(null);
  async function approveTimelineRun(runId: string) {
    setRunningApprovalId(runId);
    const tool = projectTimeline?.entries.find((entry) => entry.sourceRunId === runId && entry.tool)?.tool ?? "run";
    onFeedEvent({ type: "tool_started", tool, call_id: runId, project_id: selectedId, ts: Date.now() / 1000 } as AgentActivityEvent);
    try {
      const run = await api.approveRun(runId);
      const outcome = runOutcome(run);
      setTimelineRefreshKey((value) => value + 1);
      // The run may have solved; refresh the field as well as the project.
      if (selectedId) await refreshFromActivity(selectedId, { type: "project_changed", tool: "cae.run_solver", status: "completed" });
      setNotice({
        tone: outcome.ok ? "success" : "error",
        title: `${toolTitle(tool)} ${outcome.ok ? "finished" : "failed"}`,
        detail: outcome.message,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      onFeedEvent({ type: "tool_failed", tool, call_id: runId, project_id: selectedId, message } as AgentActivityEvent);
      setNotice({ tone: "error", title: "Approval failed", detail: message });
    } finally {
      setRunningApprovalId(null);
    }
  }

  // A run approved in another window, or before a reload, has finished: show its result.
  const runInProgress = runs.some((run) => run.status === "running");
  const sawRunInProgress = useRef(false);
  useEffect(() => {
    if (sawRunInProgress.current && !runInProgress && selectedId && !runningApprovalId) {
      void refreshFromActivity(selectedId, { type: "project_changed", tool: "cae.run_solver", status: "completed" });
    }
    sawRunInProgress.current = runInProgress;
  }, [runInProgress]);

  async function rejectTimelineRun(runId: string) {
    try {
      await api.rejectRun(runId);
      setTimelineRefreshKey((value) => value + 1); // The card leaves; that is the answer.
    } catch (error) {
      setNotice({
        tone: "error",
        title: "Reject failed",
        detail: error instanceof Error ? error.message : String(error),
      });
    }
  }

  // Resolve the saved field before the fetch effect runs. Keep the legacy
  // picker choice independent of the reviewed project's geometry toggle.
  const review = summary?.design_review;
  const reviewedField = review?.status === "ready" ? canonicalResultField(review.field) : "";
  const [legacyField, setLegacyField] = useState("von_mises");
  const [hideReviewField, setHideReviewField] = useState(false);
  useEffect(() => setHideReviewField(false), [selectedId]);
  const resultSummary = summary?.cae?.result_summary;
  const linked = Boolean(!review && summary?.project.id === selectedId && summary.members.includes(STUDY_PATH)
    && !resultSummary?.result_contract?.completed_solver_run_ids?.length);
  const externalStudy = useExternalStudy(linked ? selectedId : null, `${dataVersion}:${reviewRevision}`);
  const [linkedField, setLinkedField] = useState("von_mises");
  const selectedCaeField = review ? (hideReviewField ? "" : reviewedField) : linked ? linkedField : legacyField;
  function setSelectedCaeField(field: string) {
    if (review) setHideReviewField(!field);
    else if (linked) setLinkedField(field);
    else setLegacyField(field);
  }
  const [fieldOverlayConfig, setFieldOverlayConfig] = useState<FieldOverlayConfig | null>(null);

  const caeSummary = summary?.cae ?? null;
  const hasCaeResultArtifacts = review ? review.status === "ready" : linked ? !!externalStudy && !staleResult(resultSummary) : Boolean(
    caeSummary?.results_available ||
      (caeSummary?.result_evidence_count ?? 0) > 0 ||
      caeSummary?.solver_fields?.some((field) => field.available && field.format === "vertex_json") ||
      caeSummary?.artifact_detection?.has_results ||
      caeSummary?.artifact_detection?.has_fields ||
      caeSummary?.result_summary?.status.has_results ||
      caeSummary?.result_summary?.status.has_fields,
  );
  // A modal analysis has no loads; material and support are what every solve needs.
  const caeSetupReady = Boolean(caeSummary?.materials?.length && caeSummary?.boundary_conditions?.length);

  // Load-case / analysis-step selector state.  Defaults to the first load case
  // reported by the result summary (modal modes, multi-step static, etc.).
  const loadCases = useMemo(
    () => caeSummary?.result_summary?.load_cases ?? [],
    [caeSummary?.result_summary?.load_cases],
  );
  const [legacyLoadCaseId, setSelectedLoadCaseId] = useState<string | null>(null);
  const selectedLoadCaseId = review || linked ? null : legacyLoadCaseId;

  useEffect(() => {
    if (review || linked) return;
    if (loadCases.length === 0) {
      setSelectedLoadCaseId(null);
      return;
    }
    const valid = loadCases.some((lc) => lc.id === selectedLoadCaseId);
    if (!selectedLoadCaseId || !valid) {
      setSelectedLoadCaseId(loadCases[0].id);
    }
  }, [loadCases, review, linked]);

  const reviewRun = review?.status === "ready" ? review.run_id : null;
  const fieldRequest = useMemo(() => {
    if (!selectedId || !hasCaeResultArtifacts || !selectedCaeField || solverRevision === null) return null;
    return { selectedId, selectedCaeField, selectedLoadCaseId, reviewRun, linked };
  }, [selectedId, selectedCaeField, selectedLoadCaseId, reviewRun, linked, hasCaeResultArtifacts, geometryVersion, solverRevision]);
  const [fieldResult, setFieldResult] = useState<{
    request: typeof fieldRequest;
    descriptor: SolverFieldDescriptor | null;
  } | null>(null);
  const currentResult = fieldResult?.request === fieldRequest ? fieldResult : null;
  const activeFieldDescriptor = currentResult?.descriptor ?? null;
  const designReview: DesignReview | undefined = reviewRun && currentResult && !activeFieldDescriptor
    ? { status: "incomplete", reason: "Saved displacement data unavailable." }
    : review;

  useEffect(() => {
    // Reset manual legend controls when the project, field, or load case changes
    // so the user starts from the solver-derived range/colormap for the new result.
    setFieldOverlayConfig(null);
  }, [selectedId, selectedCaeField, selectedLoadCaseId, reviewRun]);

  useEffect(() => {
    setFieldResult(null);
    if (!fieldRequest) return;
    const { selectedId, selectedCaeField, selectedLoadCaseId, reviewRun } = fieldRequest;
    let cancelled = false;
    void api.getFieldDescriptor(selectedId, selectedCaeField, selectedLoadCaseId)
      .then((desc) => {
        if (cancelled) return;
        // A synthetic fallback must never stand in for saved solver evidence.
        if (fieldRequest.linked && (desc.project_id !== selectedId || desc.field_name !== selectedCaeField ||
          !hasVtuScalars(desc))) {
          setFieldResult({ request: fieldRequest, descriptor: null });
          return;
        }
        if (reviewRun && (desc.project_id !== selectedId || canonicalResultField(desc.field_name) !== selectedCaeField ||
          desc.source !== "frd" || desc.format !== "vertex_json" || desc.basis === "y_normalized" ||
          !desc.values?.length || desc.node_coords?.length !== desc.values.length)) {
          setFieldResult({ request: fieldRequest, descriptor: null });
          return;
        }
        setFieldResult({ request: fieldRequest, descriptor: desc });
      })
      .catch(() => { if (!cancelled) setFieldResult({ request: fieldRequest, descriptor: null }); });
    return () => { cancelled = true; };
  }, [fieldRequest]);

  const copyPointerText = useCallback((text: string) => {
    if (!text.trim()) return;
    void navigator.clipboard?.writeText(text).catch(() => undefined);
    setNotice({ tone: "success", title: "Copied for MCP agent", detail: text });
  }, []);

  return {
    modelKey,
    pointerContextValue,
    notice: notice?.packageUploadId && (designReview || notice.packageUploadId !== selectedId) ? null : notice,
    runtimeNotice,
    setNotice,
    setRuntimeNotice,
    selectedProject,
    summary,
    sidebarCollapsed,
    setSidebarCollapsed,
    setSettingsOpen,
    busy,
    selectedId,
    projects,
    runBusyTask,
    refreshProjects,
    runWorkbenchImportFlow,
    runDesignStudyCandidates,
    restoreCadSnapshot,
    approveTimelineRun,
    rejectTimelineRun,
    runtimeReady,
    runtimeProvider,
    liveSyncStatus,
    liveSyncDetail,
    liveSyncLastEventAt,
    proposal,
    dismissProposal,
    pendingApprovals,
    grants,
    grantsStale,
    revokeGrant,
    resolveApproval,
    effectiveViewerFormat,
    savedStepPreview: Boolean(packageFormat && modelId && selectedProject?.id === modelId &&
      selectedProject.updated_at && summary?.project.updated_at === selectedProject.updated_at &&
      (members.includes("geometry/source.step") || members.includes("geometry/generated.step"))),
    activeFieldDescriptor,
    selectedCaeField,
    setSelectedCaeField,
    selectedLoadCaseId,
    setSelectedLoadCaseId,
    loadCases: linked ? [] : loadCases,
    linked,
    externalStudy,
    missingExternalField: linked && !!currentResult && !activeFieldDescriptor,
    fieldOverlayConfig,
    setFieldOverlayConfig,
    designReview,
    caeResultsAvailable: hasCaeResultArtifacts && designReview?.status !== "incomplete",
    caeSetupReady,
    dataVersion,
    fieldRegions,
    feed,
    readOnlyTools,
    requestSolve,
    runningApprovalId,
    effectiveViewerUrl,
    selection,
    select,
    clearSelection,
    copyPointerText,
    cadGenerationProgress,
    highlightedFaceIds,
    brepSnapshot,
    settingsOpen,
    runtime,
    runtimeDraft,
    runtimeBusy,
    llmConfig,
    llmReady,
    apiKey,
    apiKeyHydrated,
    updateApiKey,
    updateRuntimeDraft,
    updateLlmConfig,
    applyLlmProviderPreset,
    restoreDefaultLlmConfig,
    handleLlmTestResult,
    runRuntimeTask,
    restoreRuntimeDefaults,
    optimizationStudy,
    editComparison,
    optimizationConvergence,
    editDiff,
    revision,
    shownChange: revision?.projectId === selectedId && revision.version === viewerVersion ? shownChange : null,
    dismissChange,
    stepHistory,
    stepping,
    selectionShared,
    selectionRevision: selectionReady ? revision : null,
    setViewAxes,
    sizingSweepReport,
    meshConvergenceReport,
    toleranceStackupReport,
    projectTimeline,
    caeSetupOverlay: linked ? savedSetupOverlay : caeSetupOverlay,
    meshDiagnostics,
    editableParameters,
    critiqueFindings,
    critiqueCredibility,
    standardFastenerPlan,
    refreshGeometry,
  };
}
