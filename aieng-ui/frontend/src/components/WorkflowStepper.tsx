import { useId, useState } from "react";
import { Check, Clipboard } from "lucide-react";
import { resolveWorkflowStages, type WorkflowSignals } from "../app/workflowStage";

type WorkflowStepperProps = WorkflowSignals & { setupPrompt?: string | null };

function SetupHandoff({ prompt }: { prompt: string }) {
  const hintId = useId();
  const [status, setStatus] = useState<"idle" | "copied" | "manual">("idle");

  // Keep feedback local so copying never replaces an import or validation notice.
  async function copy() {
    try {
      await navigator.clipboard.writeText(prompt);
      setStatus("copied");
    } catch {
      setStatus("manual");
    }
  }

  return (
    <div className="workflow-handoff">
      <button type="button" className="mission-action-primary" onClick={copy} aria-describedby={hintId}>
        <Clipboard size={15} aria-hidden />
        <span>Copy prompt</span>
      </button>
      <span id={hintId} role="status">
        {status === "copied" && <strong>Copied. </strong>}
        {status === "manual" && <strong>Copy the text below manually. </strong>}
        Paste into your connected MCP agent’s chat.
      </span>
      {status === "manual" && <code>{prompt}</code>}
    </div>
  );
}

/**
 * Compact "Model → Setup → Solve → Results" progress strip — the single
 * "where am I / what's next" signal. Renders nothing until a project is selected
 * (the onboarding guide covers the empty case).
 */
export function WorkflowStepper(signals: WorkflowStepperProps) {
  const stages = resolveWorkflowStages(signals);
  if (stages.length === 0) return null;
  const active = stages.find((s) => s.status === "active");

  return (
    <div className="workflow-stepper" aria-label="Project workflow">
      <ol className="workflow-stepper-track">
        {stages.map((stage, i) => (
          <li key={stage.key} aria-current={stage.status === "active" ? "step" : undefined} className={`workflow-step is-${stage.status}`}>
            <span className="workflow-step-marker" aria-hidden>
              {stage.status === "done" ? <Check size={12} /> : i + 1}
            </span>
            <span className="workflow-step-label">{stage.label}</span>
          </li>
        ))}
      </ol>
      {active ? <p className="workflow-step-hint">{active.hint}</p> : null}
      {active?.key === "setup" && signals.setupPrompt && (
        <SetupHandoff key={signals.setupPrompt} prompt={signals.setupPrompt} />
      )}
    </div>
  );
}
