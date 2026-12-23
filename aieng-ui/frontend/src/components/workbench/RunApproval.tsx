import type { ProjectTimelineEntry } from "../../app/projectTimeline";

type RunApprovalProps = {
  entries: ProjectTimelineEntry[];
  /** Run whose approval is executing right now. */
  runningId: string | null;
  onApprove(runId: string): void;
  onReject(runId: string): void;
};

/** Steps requested from this window that wait for their own approval. */
export function RunApproval({ entries, runningId, onApprove, onReject }: RunApprovalProps) {
  const waiting = entries.filter((entry) => entry.actionableApproval && entry.sourceRunId !== "activity");
  if (!waiting.length) return null;
  return (
    <div className="pending-approvals" role="region" aria-label="Requested runs">
      {waiting.map((entry) => (
        <div className="pending-approval-card" key={entry.id}>
          <div className="pending-approval-head">
            <strong>{entry.sourceRunId === runningId ? "Running" : "Approve this run?"}</strong>
            <code>{entry.tool}</code>
          </div>
          <p className="pending-approval-text">
            {entries.find((item) => item.id === `${entry.sourceRunId}:run`)?.title ?? entry.title}
          </p>
          {entry.sourceRunId === runningId ? (
            <p className="pending-approval-text" role="status">A solve can take minutes. It cannot be cancelled from here.</p>
          ) : (
            <div className="pending-approval-actions">
              <button type="button" onClick={() => onApprove(entry.sourceRunId)}>Approve</button>
              <button type="button" className="ghost-button" onClick={() => onReject(entry.sourceRunId)}>Deny</button>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
