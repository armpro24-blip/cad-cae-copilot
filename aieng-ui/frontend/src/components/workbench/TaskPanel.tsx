import { useMemo, useState } from "react";
import { Copy, Play, X } from "lucide-react";

import { agentTaskText, CHANGE_SCOPES, type AgentTask, type ChangeScope } from "../../app/agentTask";
import { partNodes } from "../../app/modelTree";
import { translateText } from "../../i18n";
import type { BrepGraphSnapshot, PickedFace } from "../../appTypes";
import type { EditableParameter, ProjectRecord } from "../../types";
import { ConnectAgentLink } from "../ConnectAgentLink";
import { EditableParametersPanel } from "../EditableParametersPanel";
import { ParametricEditProposalPanel } from "../ParametricEditProposalPanel";

type TaskPanelProps = {
  project: ProjectRecord;
  goal: string;
  onGoal(goal: string): void;
  scope: ChangeScope;
  missingTarget: boolean;
  onScope(scope: ChangeScope): void;
  keepSetup: boolean;
  onKeepSetup(keepSetup: boolean): void;
  selection: PickedFace[];
  selectionRevision: AgentTask["selectionRevision"];
  /** The connected agent can read the selection itself. */
  selectionShared: boolean;
  onSelect(item: PickedFace, additive: boolean): void;
  loadCase: string | null;
  brep: BrepGraphSnapshot | null;
  parameters: EditableParameter[];
  hasSetup: boolean;
  /** A mesh-and-solve run is waiting for approval or working. */
  solvePending: boolean;
  onGeometryEdited(): void;
  /** Ask for a mesh-and-solve run; it still waits for approval. */
  onRequestSolve(): void;
};

const SETUP_GOAL =
  "Set up a static analysis: ask me for the material, loads, constraints and any limits the part must meet. Do not run the solver yet.";

/** State a goal about the selected objects and hand it to the connected agent. */
export function TaskPanel({
  project, goal, onGoal, scope, missingTarget, onScope, keepSetup, onKeepSetup,
  selection, selectionRevision, selectionShared, onSelect, loadCase, brep,
  parameters, hasSetup, solvePending, onGeometryEdited, onRequestSolve,
}: TaskPanelProps) {
  const [copied, setCopied] = useState<{ text: string; ok: boolean } | null>(null);
  const [writeOpen, setWriteOpen] = useState(false);
  // A goal filled in from a check, or a lost target, has to be seen.
  const writing = writeOpen || Boolean(goal.trim()) || missingTarget;
  const [edit, setEdit] = useState<{ param: EditableParameter; value: number } | null>(null);

  const text = missingTarget || !goal.trim() ? null : agentTaskText({
    projectId: project.id, projectName: project.name, goal, selection, selectionRevision, scope, keepSetup: hasSetup && keepSetup, loadCase,
  });
  const copyState = copied?.text === text ? copied : null;

  async function copy() {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied({ text, ok: true });
    } catch {
      setCopied({ text, ok: false });
    }
  }

  // Dimensions of the selected parts (or of the part a selected face belongs to), plus shared ones.
  const relevant = useMemo(() => {
    const picked = new Set(selection.flatMap((item) => [item.pointer, ...(item.faceIds ?? []).map((id) => `@face:${id}`)]));
    const names = new Set(partNodes(brep)
      .filter((part) => part.faces.some((face) => picked.has(face.pointer)))
      .map((part) => part.item.label));
    return names.size ? parameters.filter((param) => names.has(param.feature_name) || param.scope !== "local") : parameters;
  }, [selection, brep, parameters]);

  return (
    <>
      <section className="wb-section" aria-label="Task">
        <h3><span>Selected</span></h3>
        {selection.length ? (
          <ul className="wb-chips">
            {selection.map((item) => (
              <li key={item.pointer} title={item.detail}>
                <span className="wb-ellipsis" data-i18n-skip={item.kind === "part" || item.kind === "hotspot" || undefined}>{item.label}</span>
                <small className="wb-ellipsis">{item.brief}</small>
                <button type="button" className="wb-icon-button" aria-label={`Remove ${item.label}`} onClick={() => onSelect(item, true)}>
                  <X aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        ) : missingTarget ? (
          <p className="wb-hint" role="status">Select a target again or choose “Anything in the model” below.</p>
        ) : (
          <p className="wb-empty">Click a part or face, then tell your agent what to do with “this”.</p>
        )}
        {selection.length > 0 && (
          <p className="wb-hint" role="status">
            {selectionShared ? "Tell your agent what to do with “this”. It sees your selection." : "Your agent cannot see this selection yet."}
          </p>
        )}

        <details className="wb-more" open={writing} onToggle={(event) => setWriteOpen(event.currentTarget.open)}>
          <summary>Write the task here instead</summary>
          <label className="wb-field">
            <span>Goal</span>
            <textarea
              rows={3}
              value={goal}
              placeholder={hasSetup ? "e.g. Cut the peak stress by 30% without adding more than 50 g" : "e.g. Add two M6 holes on the left side"}
              onChange={(event) => onGoal(event.target.value)}
            />
          </label>
          <label className="wb-field">
            <span>May change</span>
            <select
              value={selection.length || missingTarget ? scope : "model"}
              disabled={!selection.length && !missingTarget}
              onChange={(event) => onScope(event.target.value as ChangeScope)}
            >
              {Object.entries(CHANGE_SCOPES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </label>
          {hasSetup && (
            <label className="wb-check">
              <input type="checkbox" checked={keepSetup} onChange={(event) => onKeepSetup(event.target.checked)} />
              <span>Keep loads, supports and material</span>
            </label>
          )}
          <button type="button" className="wb-button is-primary" disabled={!text} onClick={() => void copy()}>
            <Copy aria-hidden />
            <span>Copy task for agent</span>
          </button>
          {!hasSetup && !goal && (
            <button type="button" className="wb-link" onClick={() => onGoal(translateText(SETUP_GOAL))}>Start with an analysis setup</button>
          )}
          {copyState?.ok && <p className="wb-hint" role="status">Copied. Paste it into your agent; its steps appear below as it works.</p>}
          {copyState && !copyState.ok && (
            <div role="status">
              <p className="wb-hint">Copy the text below manually.</p>
              <code className="wb-task-text">{text}</code>
            </div>
          )}
          {!copyState && text && (
            <p className="wb-hint">
              <span>Paste it into your agent; the workbench cannot start one.</span>{" "}
              <ConnectAgentLink />
            </p>
          )}
          {text && (
            <details className="wb-more">
              <summary>What the agent receives</summary>
              <pre className="wb-task-text" data-i18n-skip>{text}</pre>
            </details>
          )}
        </details>
      </section>

      <section className="wb-section" aria-label="Do it yourself">
        <h3><span>Without an agent</span></h3>
        <EditableParametersPanel
          parameters={relevant}
          onPreview={(param, value) => setEdit({ param, value })}
          onReviewOutdated={() => setEdit(null)}
          review={edit && {
            param: edit.param,
            card: (
              <ParametricEditProposalPanel
                projectId={project.id}
                param={edit.param}
                value={edit.value}
                hasSetup={hasSetup}
                onApplied={() => { setEdit(null); onGeometryEdited(); }}
                onCancelled={() => setEdit(null)}
              />
            ),
          }}
        />
        {hasSetup ? (
          <button type="button" className="wb-button" disabled={solvePending} onClick={onRequestSolve}>
            <Play aria-hidden />
            <span>Mesh and solve…</span>
          </button>
        ) : (
          <p className="wb-hint">Solving needs a material, a support and a load first. Your agent sets them from a plain sentence.</p>
        )}
      </section>
    </>
  );
}
