import { Check, X } from "lucide-react";
import { useState } from "react";

import type { ActiveGrant, ApprovalScope, PendingApproval } from "../app/pendingApprovals";

type PendingApprovalsProps = {
  approvals: PendingApproval[];
  grants: ActiveGrant[];
  grantsStale: boolean;
  onRevoke(id: string): void;
  onResolve(permissionId: string, approved: boolean, scope?: ApprovalScope): void;
};

function ScopeAction({ approval, offer, onResolve }: {
  approval: PendingApproval;
  offer: ApprovalScope;
  onResolve: PendingApprovalsProps["onResolve"];
}) {
  const [calls, setCalls] = useState(Math.min(3, offer.max_calls));
  const [tools, setTools] = useState(offer.tools);
  return (
    <div className="approval-scope">
      <strong>Project: {approval.projectId}</strong>
      <code>{tools.join(", ")}</code>
      <span>Includes this call. One tool call may run multiple solves.</span>
      <details>
        <summary>Adjust tools and call limit</summary>
        {offer.tools.map(tool => (
          <label key={tool}>
            <input type="checkbox" checked={tools.includes(tool)} disabled={tool === approval.toolName}
              onChange={event => setTools(event.target.checked ? [...tools, tool] : tools.filter(t => t !== tool))} />
            {tool}
          </label>
        ))}
        <label>
          Total tool calls
          <select value={calls} onChange={event => setCalls(Number(event.target.value))}>
            {Array.from({ length: offer.max_calls }, (_, i) => <option key={i}>{i + 1}</option>)}
          </select>
        </label>
      </details>
      <button type="button" className="ghost-button"
        onClick={() => onResolve(approval.permissionId, true, { tools, max_calls: calls })}>
        {`Allow up to ${calls} tool ${calls === 1 ? "call" : "calls"} · 30 min`}
      </button>
    </div>
  );
}

/** Managed approvals and revocable project grants in the live viewer. */
export function PendingApprovals({ approvals, grants, grantsStale, onRevoke, onResolve }: PendingApprovalsProps) {
  if (!approvals.length && !grants.length && !grantsStale) return null;
  return (
    <div className="pending-approvals" role="region" aria-label="Agent approval requests">
      {approvals.map((approval) => (
        <div key={approval.permissionId} className="pending-approval-card">
          <div className="pending-approval-head">
            <strong className="mission-review">Review pending approval</strong>
            <code>{approval.toolName}</code>
          </div>
          {approval.explanation ? <p className="pending-approval-text">{approval.explanation}</p> : null}
          {approval.codePreview ? (
            <details className="pending-approval-code">
              <summary>Preview</summary>
              <pre>{approval.codePreview}</pre>
            </details>
          ) : null}
          <div className="pending-approval-actions">
            <button type="button" onClick={() => onResolve(approval.permissionId, true)} title="Approve">
              <Check className="button-icon" />
              {approval.scopeOffer ? "Approve once" : "Approve"}
            </button>
            <button
              type="button"
              className="ghost-button"
              onClick={() => onResolve(approval.permissionId, false)}
              title="Deny"
            >
              <X className="button-icon" />
              Deny
            </button>
          </div>
          {approval.scopeOffer && (
            <ScopeAction approval={approval} offer={approval.scopeOffer} onResolve={onResolve} />
          )}
        </div>
      ))}
      {grantsStale && <span className="pending-approval-card" role="status">Grant status unavailable · retrying</span>}
      {grants.map(grant => (
        <div className="pending-approval-card active-grant" key={grant.id}>
          <details>
            <summary>
              {`${grantsStale ? "Last known: " : ""}${grant.remaining_calls} tool ${grant.remaining_calls === 1 ? "call" : "calls"} left`
                + ` · until ${new Date(grant.expires_at * 1000).toLocaleTimeString()}`}
            </summary>
            Project: {grant.project_id}
            <code>{grant.tools.join(", ")}</code>
          </details>
          <button type="button" className="ghost-button" onClick={() => onRevoke(grant.id)}
            aria-label={`Revoke ${grant.tools.join(", ")} for project ${grant.project_id}`}>Revoke</button>
        </div>
      ))}
    </div>
  );
}
