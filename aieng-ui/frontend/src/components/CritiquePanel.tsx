import { useMemo } from "react";

import {
  fastenerPlanHasMatches,
  fastenerPlanSummary,
  groupFindingsBySeverity,
  SEVERITY_LABEL,
  type Severity,
} from "../app/critiqueFindings";
import type { CredibilityStamp, CritiqueFinding, StandardFastenerPlanSummary } from "../types";
import { CredibilityBadge } from "./CredibilityBadge";
import { PanelShell } from "./PanelShell";

type CritiquePanelProps = {
  findings: CritiqueFinding[];
  standardFastenerPlan?: StandardFastenerPlanSummary | null;
  /** Shared V&V-40 credibility stamp for this critique (#218). */
  credibility?: CredibilityStamp | null;
};

/**
 * Read-only manufacturability/engineering critique (the audit behind cad.critique)
 * grouped by severity, each with its suggested fix. The agent proposes and makes
 * the change; the panel never mutates geometry.
 */
export function CritiquePanel({ findings, standardFastenerPlan, credibility }: CritiquePanelProps) {
  const safeFindings = findings ?? [];
  const groups = useMemo(() => groupFindingsBySeverity(safeFindings), [safeFindings]);
  const fastenerPlan = fastenerPlanHasMatches(standardFastenerPlan) ? standardFastenerPlan : null;
  const fastenerSummary = fastenerPlanSummary(fastenerPlan);

  if (!safeFindings.length && !fastenerPlan) return null;

  return (
    <PanelShell
      storageKey="critique"
      title="Engineering critique"
      status={
        <span className="critique-headstatus">
          <CredibilityBadge credibility={credibility} />
          <span className="critique-count">
            {`${safeFindings.length} finding${safeFindings.length !== 1 ? "s" : ""}`}
          </span>
        </span>
      }
    >
      {fastenerPlan ? (
        <div className="critique-fastener-plan">
          <div className="critique-fastener-head">
            <strong>Standard fasteners</strong>
            {fastenerSummary ? <span>{fastenerSummary}</span> : null}
          </div>
          <div className="critique-fastener-note">
            Advisory only. Geometry changes still go through your agent.
          </div>
        </div>
      ) : null}

      {groups.map((group) => (
        <div key={group.severity} className="critique-group">
          <div className={`critique-sev critique-sev-${group.severity as Severity}`}>
            {SEVERITY_LABEL[group.severity]}
            <span className="critique-sev-count">{group.findings.length}</span>
          </div>

          {group.findings.map((finding: CritiqueFinding, index) => {
            return (
              <div key={`${finding.rule ?? "rule"}-${finding.feature ?? index}`} className="critique-row">
                <div className="critique-row-main">
                  <span className="critique-rule">{finding.rule ?? finding.category ?? "finding"}</span>
                  {finding.feature ? <code className="critique-feature">{finding.feature}</code> : null}
                  <span className="critique-observation">{finding.observation}</span>
                  {finding.suggested_fix ? <span className="critique-suggestion">{finding.suggested_fix}</span> : null}
                </div>
              </div>
            );
          })}
        </div>
      ))}
    </PanelShell>
  );
}
