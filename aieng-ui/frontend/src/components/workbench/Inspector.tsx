import { useEffect, useMemo, useState } from "react";

import { translateText } from "../../i18n";
import type { ChangeScope } from "../../app/agentTask";
import { useBrowserStorageState } from "../../app/useBrowserStorageState";
import type { useWorkbenchApp } from "../../app/useWorkbenchApp";
import { BOMPanel } from "../BOMPanel";
import { CritiquePanel } from "../CritiquePanel";
import { EditDiffPanel } from "../EditDiffPanel";
import { MaterialLibraryPanel } from "../MaterialLibraryPanel";
import { MeshConvergencePanel } from "../MeshConvergencePanel";
import { OptimizationPanel } from "../OptimizationPanel";
import { ProjectTimelinePanel } from "../ProjectTimelinePanel";
import { SizingSweepPanel } from "../SizingSweepPanel";
import { StandardPartsPanel } from "../StandardPartsPanel";
import { ToleranceStackupPanel } from "../ToleranceStackupPanel";
import { ComparePanel, StudyComparison } from "./ComparePanel";
import { RunFeed } from "./RunFeed";
import { TaskPanel } from "./TaskPanel";

const TABS = { task: "Task", compare: "Compare", checks: "Checks", library: "Library" } as const;
type Tab = keyof typeof TABS;

type InspectorProps = {
  app: ReturnType<typeof useWorkbenchApp>;
  outlineShown: boolean;
  onOutline(glb: ArrayBuffer | null): void;
};

/** Everything about the open project that is not the model itself. */
export function Inspector({ app, outlineShown, onOutline }: InspectorProps) {
  const [tab, setTab] = useBrowserStorageState<Tab>("aieng.inspector.tab", "task", { storage: "session" });
  const active = tab in TABS ? tab : "task";
  const [goal, setGoal] = useState("");
  const [scope, setScope] = useState<ChangeScope>("adjacent");
  const [keepSetup, setKeepSetup] = useState(true);
  const [draftHadSelection, setDraftHadSelection] = useState(false);
  const hasSelection = Boolean(app.selection?.length);
  const hasGoal = Boolean(goal.trim());
  useEffect(() => {
    if (!hasGoal) setDraftHadSelection(false);
    else if (hasSelection) setDraftHadSelection(true);
  }, [hasGoal, hasSelection]);

  useEffect(() => {
    setGoal("");
    setDraftHadSelection(false);
    setScope("adjacent");
    setKeepSetup(true);
  }, [app.selectedId]);

  // Suggestions from checks and studies become the goal of the next task.
  const draftGoal = (draft: string) => {
    setGoal(translateText(draft.trim()));
    setTab("task");
  };
  const notify = (title: string, detail: string) => app.setNotice({ tone: "info", title, detail });
  const cae = app.summary?.cae;
  const runs = useMemo(
    () => cae?.result_summary?.result_contract?.completed_solver_run_ids ?? [],
    [cae?.result_summary],
  );

  return (
    <aside className="wb-inspector" aria-label="Project inspector">
      <div className="wb-tabs" role="tablist" aria-label="Project inspector sections">
        {(Object.keys(TABS) as Tab[]).map((key) => (
          <button key={key} type="button" role="tab" aria-selected={active === key} onClick={() => setTab(key)}>
            {TABS[key]}
          </button>
        ))}
      </div>
      <div className="wb-tab-body" role="tabpanel" aria-label={TABS[active]}>
        {active === "task" && app.selectedProject && (
          <>
            <TaskPanel
              key={app.selectedId}
              project={app.selectedProject}
              goal={goal}
              onGoal={setGoal}
              scope={scope}
              missingTarget={draftHadSelection && !hasSelection && scope !== "model"}
              onScope={setScope}
              keepSetup={keepSetup}
              onKeepSetup={setKeepSetup}
              selection={app.selection ?? []}
              selectionRevision={app.selectionRevision}
              selectionShared={Boolean(app.selectionShared)}
              onSelect={app.select}
              loadCase={app.selectedLoadCaseId ?? null}
              brep={app.brepSnapshot}
              parameters={app.editableParameters ?? []}
              hasSetup={Boolean(app.caeSetupReady)}
              solvePending={(app.projectTimeline?.entries ?? []).some(
                (entry) => entry.actionableApproval && entry.tool === "cae.run_simulation_pipeline",
              )}
              onGeometryEdited={() => void app.refreshGeometry()}
              onRequestSolve={() => void app.requestSolve()}
            />
            <RunFeed items={app.feed ?? []} readOnlyTools={app.readOnlyTools ?? new Set()} />
          </>
        )}
        {active === "compare" && (
          <>
            {app.linked ? (
              <StudyComparison study={app.externalStudy} projects={app.projects} onOpen={app.refreshProjects} />
            ) : <ComparePanel
              projectId={app.selectedId}
              runs={runs}
              version={app.dataVersion}
              materials={cae?.materials ?? []}
              outlineShown={outlineShown}
              onOutline={onOutline}
            />}
            <EditDiffPanel editDiff={app.editDiff} />
            <SizingSweepPanel report={app.sizingSweepReport} onUseInChat={draftGoal} />
            <OptimizationPanel
              study={app.optimizationStudy}
              editComparison={app.editComparison}
              convergence={app.optimizationConvergence}
              onRunCandidates={app.runDesignStudyCandidates}
              running={app.busy}
              onUseInChat={draftGoal}
            />
          </>
        )}
        {active === "checks" && (
          <>
            {!app.meshConvergenceReport && !app.critiqueFindings?.length && !app.toleranceStackupReport && (
              <section className="wb-section">
                <h3><span>Checks</span></h3>
                <p className="wb-empty">Nothing recorded yet. Ask your agent for a manufacturability check, a mesh convergence study or a tolerance stack-up.</p>
              </section>
            )}
            <MeshConvergencePanel report={app.meshConvergenceReport} onUseInChat={draftGoal} />
            <CritiquePanel
              findings={app.critiqueFindings ?? []}
              standardFastenerPlan={app.standardFastenerPlan}
              credibility={app.critiqueCredibility}
              onUseInChat={draftGoal}
            />
            <ToleranceStackupPanel report={app.toleranceStackupReport} onUseInChat={draftGoal} />
            <ProjectTimelinePanel
              timeline={app.projectTimeline}
              onRestoreSnapshot={app.restoreCadSnapshot}
              onApproveRun={app.approveTimelineRun}
              onRejectRun={app.rejectTimelineRun}
              onCopyNextAction={app.copyPointerText}
            />
          </>
        )}
        {active === "library" && (
          <>
            <MaterialLibraryPanel projectId={app.selectedId} onApplyAssignment={draftGoal} />
            <StandardPartsPanel projectId={app.selectedId} onNotice={notify} />
            <BOMPanel projectId={app.selectedId} onNotice={notify} />
          </>
        )}
      </div>
    </aside>
  );
}
