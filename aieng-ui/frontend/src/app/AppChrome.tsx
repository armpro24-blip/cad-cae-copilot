import { useEffect, useMemo, useState } from "react";
import { FileText, PanelLeft, PanelRight, Settings, X } from "lucide-react";

import { api } from "../api";
import { NoticeCenter } from "../components/common";
import { OnboardingGuide } from "../components/OnboardingGuide";
import { PendingApprovals } from "../components/PendingApprovals";
import { PointerProvider } from "../components/PointerText";
import { RuntimeSettingsDrawer } from "../components/settings/RuntimeSettingsDrawer";
import { ViewerPane } from "../components/ViewerPane";
import { ComparePage } from "../components/ComparePage";
import { ConvertPage } from "../components/ConvertPage";
import { ChangeNote } from "../components/workbench/ChangeNote";
import { DesignRestrictions } from "../components/workbench/DesignRestrictions";
import { ExportMenu } from "../components/workbench/ExportMenu";
import { Inspector } from "../components/workbench/Inspector";
import { ModelBrowser } from "../components/workbench/ModelBrowser";
import { ProjectSwitcher } from "../components/workbench/ProjectSwitcher";
import { RunApproval } from "../components/workbench/RunApproval";
import { StatusStrip } from "../components/workbench/StatusStrip";
import { UndoRedo } from "../components/workbench/UndoRedo";
import { OPEN_ACCEPT } from "./conversion";
import { diameterFocus } from "./changeHighlights";
import { isEmbedMode } from "./embed";
import { resolveOnboarding } from "./onboarding";
import { useBrowserStorageState } from "./useBrowserStorageState";
import { useFileIntake } from "./useFileIntake";
import type { useWorkbenchApp } from "./useWorkbenchApp";
import { staleResult } from "./verdicts";

type AppChromeProps = {
  app: ReturnType<typeof useWorkbenchApp>;
};

export function AppChrome({ app }: AppChromeProps) {
  const embed = isEmbedMode();
  const [inspectorOpen, setInspectorOpen] = useBrowserStorageState("aieng.inspector.open", true, { storage: "local" });
  const [reviewPacketExporting, setReviewPacketExporting] = useState(false);
  const [compareGlb, setCompareGlb] = useState<ArrayBuffer | null>(null);
  const change = app.shownChange?.change;
  const focus = useMemo(() => diameterFocus(change, app.brepSnapshot), [change, app.brepSnapshot]);
  const [expanded, setExpanded] = useState<typeof change>();

  // In embed mode (VS Code webview iframe), relay the selected geometry to the
  // host shell so its handoff can target the selected @face: pointers.
  useEffect(() => {
    if (!embed || typeof window === "undefined" || window.parent === window) return;
    window.parent.postMessage(
      {
        kind: "selectionChanged",
        pointers: (app.selection ?? []).map((item) => item.pointer).filter((pointer) => pointer.startsWith("@")),
      },
      "*",
    );
  }, [embed, app.selection]);

  const guide = resolveOnboarding({
    hasProjects: app.projects.length > 0,
    hasViewerAsset: Boolean(app.effectiveViewerUrl || app.designReview || app.activeFieldDescriptor),
    selectedProjectName: app.selectedProject?.name,
    status: app.selectedProject?.status,
  });
  const intake = useFileIntake(app, { into: guide.kind === "none" ? null : app.selectedId, enabled: !embed });
  const projectApprovals = useMemo(
    () => app.pendingApprovals.filter((item) => !item.projectId || item.projectId === app.selectedId),
    [app.pendingApprovals, app.selectedId],
  );
  const requestedRuns = app.projectTimeline?.entries ?? [];
  const waiting = projectApprovals.length
    + requestedRuns.filter((entry) => entry.actionableApproval && entry.sourceRunId !== app.runningApprovalId && entry.sourceRunId !== "activity").length;
  const showInspector = Boolean(app.selectedProject) && !app.designReview && inspectorOpen;
  const showBrowser = !embed && !app.sidebarCollapsed && Boolean(app.brepSnapshot) && guide.kind !== "unreadable";
  const result = app.summary?.cae?.result_summary;
  const stale = staleResult(result);
  // The approval card shows in this window; in an embedded view the agent asks.
  const canSolve = !embed && app.caeSetupReady && !requestedRuns.some((entry) => entry.actionableApproval && entry.tool === "cae.run_simulation_pipeline");

  async function exportReviewSupportPacket() {
    if (!app.selectedId) return;
    setReviewPacketExporting(true);
    try {
      const packet = await api.exportReviewSupportPacket(app.selectedId, { include_preview_markdown: true });
      if (!packet.ok) {
        app.setNotice({
          tone: "error",
          title: "Review packet export failed",
          detail: [...(packet.errors ?? []), ...(packet.warnings ?? [])].join(" ") || "The packet could not be exported.",
        });
        return;
      }
      const paths = [packet.markdown_path, packet.manifest_path].filter(Boolean).join(", ");
      app.setNotice({
        tone: "success",
        title: "Review packet exported",
        detail: paths ? `Wrote ${paths}` : `Wrote packet ${packet.packet_id}.`,
      });
      app.refreshGeometry();
    } catch (err) {
      app.setNotice({
        tone: "error",
        title: "Review packet export failed",
        detail: err instanceof Error ? err.message : "The packet could not be exported.",
      });
    } finally {
      setReviewPacketExporting(false);
    }
  }

  return (
    <PointerProvider value={app.pointerContextValue}>
      <NoticeCenter
        notice={app.notice ?? app.runtimeNotice}
        onDismiss={() => {
          if (app.notice) {
            app.setNotice(null);
          } else {
            app.setRuntimeNotice(null);
          }
        }}
      />
      <div className={embed ? "wb embed-mode" : "wb"}>
        <ConvertPage handed={intake.handed} onClosed={intake.clearHanded} onOpen={(file, result) => void intake.openConverted(file, result)} />
        <ComparePage handed={intake.compared} onClosed={intake.clearCompared} />
        {intake.dragging && <div className="wb-drop" aria-hidden><span>Drop to open</span></div>}
        {!embed && (
          <header className="wb-top">
            <button
              type="button"
              className="wb-icon-button"
              aria-pressed={!app.sidebarCollapsed}
              aria-label="Model browser"
              title="Model browser"
              onClick={() => app.setSidebarCollapsed(!app.sidebarCollapsed)}
            >
              <PanelLeft aria-hidden />
            </button>
            <h1>AIENG</h1>
            <ProjectSwitcher
              projects={app.projects}
              selectedId={app.selectedId}
              busy={app.busy}
              runBusyTask={app.runBusyTask}
              refreshProjects={app.refreshProjects}
              onImport={(file) => void intake.take(file)}
              setNotice={app.setNotice}
            />
            {app.revision && app.revision.canUndo !== undefined && (
              <div className="wb-history">
                <UndoRedo
                  canUndo={app.revision.canUndo && !app.stepping && !app.busy}
                  canRedo={Boolean(app.revision.canRedo) && !app.stepping && !app.busy}
                  onStep={(redo) => void app.stepHistory(redo)}
                />
              </div>
            )}
            {(app.designReview || waiting > 0) && (
              <div className="wb-top-status" aria-label="Workbench project status">
                {app.designReview && (
                  <span className={app.designReview.status === "ready" ? "wb-badge" : "wb-badge is-bad"}>
                    {app.designReview.status === "ready" ? "Review saved" : "Review incomplete"}
                  </span>
                )}
                {waiting > 0 && (
                  <span className="wb-badge is-warn"><span>Approvals</span> <strong>{waiting} waiting</strong></span>
                )}
              </div>
            )}
            <div className="wb-top-actions">
              {app.selectedId && (
                <>
                  <button
                    type="button"
                    className="wb-button"
                    title="Report — a readable engineering summary (opens in a new tab)"
                    onClick={() => window.open(api.projectReportUrl(app.selectedId!), "_blank", "noopener,noreferrer")}
                  >
                    <FileText aria-hidden />
                    <span>Report</span>
                  </button>
                  <ExportMenu
                    key={app.selectedId}
                    projectId={app.selectedId}
                    members={app.summary?.project.id === app.selectedId ? app.summary.members : undefined}
                    hasResults={app.summary?.project.id === app.selectedId && Boolean(app.summary.cae?.result_summary?.status?.has_results)}
                    hasProposal={Boolean(app.proposal)}
                    packetBusy={reviewPacketExporting}
                    onEvidencePacket={() => void exportReviewSupportPacket()}
                    setNotice={app.setNotice}
                  />
                </>
              )}
              <button
                type="button"
                className="wb-icon-button"
                aria-label="Settings"
                title="Settings"
                onClick={() => app.setSettingsOpen(true)}
              >
                <Settings aria-hidden />
              </button>
              <button
                type="button"
                className="wb-icon-button"
                aria-pressed={inspectorOpen}
                aria-label="Side panel"
                title="Side panel"
                onClick={() => setInspectorOpen(!inspectorOpen)}
              >
                <PanelRight aria-hidden />
              </button>
            </div>
          </header>
        )}

        <main className={embed ? "wb-main app-main embed-main" : "wb-main"}>
          {showBrowser && (
            <ModelBrowser
              key={app.modelKey}
              brep={app.brepSnapshot}
              planStatus={app.summary?.project.id === app.selectedId ? app.summary?.package?.inspection_plan?.status : undefined}
              setup={app.caeSetupOverlay}
              regions={app.designReview ? null : app.fieldRegions}
              selection={app.selection}
              onSelect={app.select}
            />
          )}
          <ViewerPane
            key={`viewer:${app.modelKey}`}
            selectedProject={app.selectedProject}
            linked={app.linked}
            designReview={app.designReview}
            effectiveViewerFormat={app.effectiveViewerFormat}
            showSavedModel={app.savedStepPreview && app.proposal?.projectId === app.selectedId}
            dataVersion={app.dataVersion}
            activeFieldDescriptor={app.activeFieldDescriptor}
            selectedCaeField={app.selectedCaeField}
            onSelectCaeField={app.setSelectedCaeField}
            selectedLoadCaseId={app.selectedLoadCaseId}
            loadCases={app.loadCases}
            onSelectLoadCase={app.setSelectedLoadCaseId}
            caeSetupOverlay={app.caeSetupOverlay}
            caeResultsAvailable={app.caeResultsAvailable}
            resultWarning={stale?.warning}
            onSolveAgain={canSolve && stale?.solveAgain ? () => void app.requestSolve() : undefined}
            fieldRegions={app.fieldRegions}
            meshDiagnostics={app.meshDiagnostics}
            compareGlb={compareGlb}
            effectiveViewerUrl={app.effectiveViewerUrl}
            fieldOverlayConfig={app.fieldOverlayConfig}
            onFieldOverlayConfigChange={app.setFieldOverlayConfig}
            selection={app.selection}
            onSelect={app.select}
            onClearSelection={app.clearSelection}
            cadGenerationProgress={app.cadGenerationProgress}
            highlightedFaceIds={app.highlightedFaceIds}
            changedFaceIds={focus && expanded !== change ? focus : change?.changed_face_ids}
            changeNote={app.shownChange && (
              <ChangeNote {...app.shownChange} onDismiss={app.dismissChange}
                expanded={expanded === change}
                onToggle={focus ? () => setExpanded(expanded === change ? undefined : change) : undefined}
              />
            )}
            onViewChange={app.setViewAxes}
            brepSnapshot={app.brepSnapshot}
            onboarding={guide.kind !== "none" && (
              <OnboardingGuide guide={guide} projectId={app.selectedId} importing={intake.importing}>
                {!embed && (
                  <div className="wb-start-import">
                    <label className="wb-button is-primary">
                      <input
                        type="file"
                        accept={OPEN_ACCEPT}
                        disabled={app.busy}
                        onChange={(event) => {
                          const file = event.target.files?.[0];
                          if (file) void intake.take(file, app.selectedId);
                        }}
                      />
                      <span>Choose a CAD or .aieng file</span>
                    </label>
                    <a className="wb-button" href="#convert">Convert a file</a>
                    <a className="wb-button" href="#compare">Compare two files</a>
                  </div>
                )}
              </OnboardingGuide>
            )}
          />
          <div className="wb-side">
            {/* Outside the inspector: an approval must be seen even when that is folded away. */}
            <PendingApprovals
              approvals={projectApprovals}
              grants={app.grants}
              grantsStale={app.grantsStale}
              onRevoke={app.revokeGrant}
              onResolve={app.resolveApproval}
            />
            <RunApproval
              entries={requestedRuns}
              runningId={app.runningApprovalId ?? null}
              onApprove={(runId) => void app.approveTimelineRun(runId)}
              onReject={(runId) => void app.rejectTimelineRun(runId)}
            />
            {app.proposal && (
              <section className="wb-proposal" aria-label="Unsaved proposal" key={app.proposal.url}>
                <button type="button" className="wb-icon-button" aria-label="Dismiss proposal" onClick={app.dismissProposal}>
                  <X aria-hidden />
                </button>
                <details open>
                  <summary>Unsaved proposal</summary>
                  <p role="status">Export uses the saved model. To keep this change, ask your agent to verify and save it. × hides the preview. It may return on reload.</p>
                  {app.proposal.url ? (
                    <img src={app.proposal.url} alt="Unsaved CAD proposal views" onError={app.dismissProposal} />
                  ) : <p>No proposal image available.</p>}
                </details>
              </section>
            )}
            {inspectorOpen && app.summary && app.summary.project.id === app.selectedId && (
              <DesignRestrictions key={app.selectedId} regions={app.summary.cae?.protected_regions}
                features={app.summary.feature_graph?.features} expanded={Boolean(app.designReview)} />
            )}
            {showInspector && <Inspector app={app} outlineShown={Boolean(compareGlb)} onOutline={setCompareGlb} />}
          </div>
        </main>

        {app.selectedProject && !app.designReview && (
          <StatusStrip
            linked={app.linked}
            externalStudy={app.externalStudy}
            missingExternalField={app.missingExternalField}
            key={app.selectedProject.id}
            summary={app.summary?.project.id === app.selectedProject.id ? app.summary : null}
            loadCase={(app.loadCases?.length ?? 0) > 1 ? app.selectedLoadCaseId : null}
            live={app.liveSyncStatus}
          />
        )}
      </div>

      <RuntimeSettingsDrawer
        open={app.settingsOpen}
        runtime={app.runtime}
        runtimeDraft={app.runtimeDraft}
        runtimeBusy={app.runtimeBusy}
        runtimeNotice={null}
        runtimeProvider={app.runtimeProvider}
        runtimeReady={app.runtimeReady}
        llmConfig={app.llmConfig}
        llmReady={app.llmReady}
        apiKey={app.apiKey}
        onApiKeyChange={app.updateApiKey}
        onClose={() => app.setSettingsOpen(false)}
        onDraftChange={app.updateRuntimeDraft}
        onLlmChange={app.updateLlmConfig}
        onLlmPreset={app.applyLlmProviderPreset}
        onLlmRestore={app.restoreDefaultLlmConfig}
        onLlmTestResult={app.handleLlmTestResult}
        onTest={() => void app.runRuntimeTask("test", () => api.testRuntimeConfig(app.runtimeDraft!))}
        onSave={() => void app.runRuntimeTask("save", () => api.updateRuntimeConfig(app.runtimeDraft!))}
        onRestore={app.restoreRuntimeDefaults}
      />
    </PointerProvider>
  );
}
