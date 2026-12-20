import { useMemo } from "react";

import {
  isMeshConvergenceReportMeaningful,
  meshConvergenceRows,
  meshConvergenceRefineDraft,
  meshConvergenceSummary,
} from "../app/meshConvergenceReport";
import { Grid3x3 } from "lucide-react";

import type { MeshConvergenceReport } from "../types";
import { InfoTip } from "./InfoTip";
import { PanelShell } from "./PanelShell";
import { glossaryText } from "../app/glossary";

type MeshConvergencePanelProps = {
  report: MeshConvergenceReport | null;
  /** Prefill the composer with a re-run at a finer mesh draft. */
  onUseInChat?: (draft: string) => void;
};

function fmt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (Math.abs(value) < 1e-6) return value.toExponential(2);
  return value.toPrecision(4);
}

const VERDICT_CLASS: Record<string, string> = {
  converged: "mesh-verdict-ok",
  not_converged: "mesh-verdict-bad",
  indeterminate: "mesh-verdict-warn",
  no_solves: "mesh-verdict-warn",
  insufficient_grids: "mesh-verdict-warn",
  two_grid_relative_change_only: "mesh-verdict-warn",
};

export function MeshConvergencePanel({ report, onUseInChat }: MeshConvergencePanelProps) {
  const rows = useMemo(() => (report ? meshConvergenceRows(report) : []), [report]);
  const refineDraft = useMemo(() => (report ? meshConvergenceRefineDraft(report) : null), [report]);
  const stress = report?.stress_diagnosis;
  const regions = Object.entries(report?.region_strength?.regions ?? {});
  const allConverged = report?.overall_verdict === "converged" && !stress?.withhold_reinforcement;

  if (!report || !isMeshConvergenceReportMeaningful(report)) return null;
  const autoOrder = report.auto_order === true;

  return (
    <PanelShell
      storageKey="meshconvergence"
      title="Mesh convergence"
      icon={<Grid3x3 className="h-4 w-4" aria-hidden="true" />}
      status={
        <span className={allConverged ? "mesh-convergence-ok" : "mesh-convergence-caution"}>
          {meshConvergenceSummary(report)}
        </span>
      }
    >
      {stress && (
        <div className="mesh-convergence-foot">
          <strong>{stress.classification === "suspected_singularity"
            ? "Possible stress singularity"
            : stress.classification === "resolved_hotspot"
              ? "Resolved stress concentration"
              : "Inconclusive stress peak"}</strong>
          <div>{stress.reason}</div>
          <div>{stress.guidance}</div>
        </div>
      )}
      {report.region_strength && (
        <div className="mesh-convergence-foot">
          <strong>Mapped regions</strong>
          {report.region_strength.allowable_stress_mpa != null && (
            <div>Allowable: {report.region_strength.allowable_stress_mpa.toPrecision(4)} MPa</div>
          )}
          {!regions.length && <div>{report.region_strength.reasons?.join(" ")}</div>}
          {regions.map(([id, region]) => (
            <div key={id}>
              {id}: {region.action === "reinforce" ? "Review reinforcement"
                : region.action === "reduce_candidate" ? "Consider mass reduction" : "Hold"}
              {region.lower_mpa != null && region.upper_mpa != null &&
                ` · ${region.lower_mpa.toPrecision(4)} to ${region.upper_mpa.toPrecision(4)} MPa`}
              {region.reasons?.length ? ` · ${region.reasons.join(" ")}` : null}
            </div>
          ))}
          <div>Recheck every proposed change by simulation.</div>
        </div>
      )}
      {autoOrder && (
        <div className="mesh-convergence-foot">
          {report.initial_order && (
            <div>Initial elements: {report.initial_order.element_order === 2 ? "quadratic" : "linear"}. {report.initial_order.reason}</div>
          )}
          {report.solves?.length ? (
            <div>Element orders tried: {report.solves.map((solve) => solve.element_order).join(" → ")}</div>
          ) : null}
          <div>{report.next_step}</div>
        </div>
      )}
      {refineDraft && !allConverged ? (
        <div className="insp-panel-actions">
          <button
            type="button"
            className="mesh-convergence-action"
            onClick={() => onUseInChat?.(refineDraft)}
            disabled={!onUseInChat}
            title="Draft a re-run at a finer mesh into the composer"
          >
            Finer mesh
          </button>
        </div>
      ) : null}

      <div className="mesh-convergence-table-wrap">
        <table className="mesh-convergence-table">
          <thead>
            <tr>
              <th>Metric</th>
              <th>Verdict</th>
              <th>
                <span className="th-with-info">
                  GCI fine % <InfoTip text={glossaryText("gci")} label="What is GCI?" />
                </span>
              </th>
              <th>{autoOrder ? "Apparent order" : "Order"}</th>
              <th>Extrapolated</th>
              <th>Change %</th>
              <th>Grids</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.metric}>
                <td>{row.metric}</td>
                <td>
                  <span
                    className={`mesh-convergence-verdict ${VERDICT_CLASS[row.verdict] ?? "mesh-verdict-warn"}`}
                  >
                    {row.verdict}
                  </span>
                </td>
                <td>{fmt(row.gciFinePercent)}</td>
                <td>{fmt(row.apparentOrder)}</td>
                <td>{fmt(row.extrapolatedValue)}</td>
                <td>{fmt(row.relativeChangePercent)}</td>
                <td>{row.levelCount}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="mesh-convergence-foot">
        GCI is a discretization-uncertainty estimate for this geometry/refinement only — not a model-validity claim.
      </div>
    </PanelShell>
  );
}
