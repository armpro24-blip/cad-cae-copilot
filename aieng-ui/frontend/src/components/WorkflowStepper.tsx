import { useId, useState } from "react";
import { Clipboard } from "lucide-react";
import { resolveWorkflowStages, type WorkflowSignals } from "../app/workflowStage";

import type { MissionPrimaryAction } from "../app/missionControl";

type WorkflowStepperProps = WorkflowSignals & { action?: MissionPrimaryAction };

function AgentHandoff({ prompt }: { prompt: string }) {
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
      <button type="button" className="mission-action-primary" onClick={copy} aria-describedby={hintId} title="Paste into your connected MCP agent’s chat.">
        <Clipboard size={15} aria-hidden />
        <span>Copy prompt</span>
      </button>
      <span id={hintId} role="status" hidden={status === "idle"}>
        {status === "copied" && <strong>Copied. </strong>}
        {status === "manual" && <strong>Copy the text below manually. </strong>}
        Paste into your connected MCP agent’s chat.
      </span>
      {status === "manual" && <code>{prompt}</code>}
    </div>
  );
}

export function WorkflowStepper(signals: WorkflowStepperProps) {
  const stages = resolveWorkflowStages(signals);
  const active = stages.find((s) => s.status === "active");
  if (!active) return null;
  const { action } = signals;

  return (
    <div className="workflow-stepper" aria-label="Project workflow">
      <strong aria-current="step">{active.label}</strong>
      {!action && <span>{active.hint}</span>}
      {action?.kind === "draft" && action.draft && (
        <>
          <span>{action.detail}</span>
          <AgentHandoff key={action.draft} prompt={action.draft} />
        </>
      )}
    </div>
  );
}
