import { useEffect, useState } from "react";

import { api } from "../api";
import { formatNumber } from "../app/editableParameters";
import type { EditableParameter, ParametricEditProposal } from "../types";

type ParametricEditProposalPanelProps = {
  projectId: string;
  param: EditableParameter;
  value: number;
  reason?: string;
  /** Loads and supports exist, so there may be results that the change outdates. */
  hasSetup?: boolean;
  onApplied?: () => void;
  onCancelled?: () => void;
};

/**
 * Review card for a structured parametric edit proposal (#432).
 *
 * Shows the old and new value and what the change may affect before the user
 * applies it. The
 * proposal is requested on open: it changes nothing. The
 * actual CAD mutation is applied only after explicit approval via the backend
 * apply endpoint, which records a pre-edit snapshot and marks downstream CAE
 * evidence stale.
 */
export function ParametricEditProposalPanel({
  projectId,
  param,
  value,
  reason = "",
  hasSetup = false,
  onApplied,
  onCancelled,
}: ParametricEditProposalPanelProps) {
  const [proposal, setProposal] = useState<ParametricEditProposal | null>(null);
  const [loading, setLoading] = useState(true);
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [attempt, setAttempt] = useState(0);
  // A new target or value makes the shown proposal stale, and a late answer must not replace it.
  useEffect(() => {
    let current = true;
    setProposal(null);
    setError(null);
    setLoading(true);
    api.createParametricEditProposal(projectId, {
      featureId: param.feature_id ?? "",
      parameterName: param.parameter_name,
      newValue: value,
      reason,
    }).then((data) => {
      if (!current) return;
      if (data.status === "ok") setProposal(data);
      else setError("message" in data ? String(data.message) : "Proposal failed");
    }).catch((err: unknown) => {
      if (current) setError(err instanceof Error ? err.message : "Failed to create proposal");
    }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [projectId, param.feature_id, param.parameter_name, value, reason, attempt]);

  const apply = async () => {
    if (!proposal) return;
    setApplying(true);
    setError(null);
    try {
      const result = await api.applyParametricEditProposal(
        projectId,
        proposal.proposal_id,
        proposal.scope_risk?.scope === "global" || proposal.scope_risk?.scope === "unscoped",
      );
      if (result && typeof result === "object" && result.status !== "ok") {
        setError(String(result.message ?? "Applying the edit failed"));
        return;
      }
      onApplied?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to apply proposal");
    } finally {
      setApplying(false);
    }
  };

  const why = proposal?.change.reason || reason;
  const concerns = proposal ? [
    // The dimension's own row already warns about the scope it is listed under.
    ...(proposal.scope_risk && proposal.scope_risk.scope !== param.scope ? [proposal.scope_risk.reason] : []),
    ...proposal.risks.protected_features.map((risk) => risk.message),
    ...proposal.risks.design_target_impacts.map((impact) => `${impact.label ?? impact.target_id} (${impact.metric}): ${impact.reason}`),
    ...(proposal.warnings ?? []),
  ] : [];

  return (
    <div className="parametric-proposal-card">
      <strong>
        {formatNumber(param.current_value)} → {formatNumber(value)} {proposal?.change.unit}
      </strong>
      {why && <p>{why}</p>}
      {loading && <p role="status">Checking what this change affects…</p>}
      {concerns.length > 0 && <ul>{concerns.map((concern) => <li key={concern}>{concern}</li>)}</ul>}
      {proposal && hasSetup && <p>Results will describe the old size until you solve again.</p>}
      {error && <div className="parametric-proposal-error" role="alert">{error}</div>}
      <div className="parametric-proposal-actions">
        {proposal ? (
          <button type="button" className="wb-button is-primary" onClick={apply} disabled={applying}>
            {applying ? "Applying…" : "Apply"}
          </button>
        ) : !loading && (
          <button type="button" className="wb-button" onClick={() => setAttempt(attempt + 1)}>Try again</button>
        )}
        <button type="button" className="wb-button" onClick={onCancelled} disabled={applying}>Cancel</button>
      </div>
    </div>
  );
}
