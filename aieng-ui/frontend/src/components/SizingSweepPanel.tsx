import { useMemo } from "react";

import {
  isSizingSweepReportMeaningful,
  sizingSweepRunDraft,
  sizingSweepRows,
  sizingSweepSummary,
  sizingSweepWinnerDraft,
  sizingSweepWithdrawal,
} from "../app/sizingSweepReport";
import type { SizingSweepReport } from "../types";
import { PanelShell } from "./PanelShell";

type SizingSweepPanelProps = {
  report: SizingSweepReport | null;
  /** Put "Set <param> to <winner>" into the agent task. */
  onUseInChat?: (draft: string) => void;
};

function fmt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (Math.abs(value) < 1e-6) return value.toExponential(2);
  return value.toPrecision(4);
}

const STATUS_CLASS: Record<string, string> = {
  feasible: "sizing-status-ok",
  infeasible: "sizing-status-bad",
  withdrawn: "sizing-status-warn",
  unknown: "sizing-status-warn",
  error: "sizing-status-warn",
};

export function SizingSweepPanel({ report, onUseInChat }: SizingSweepPanelProps) {
  const rows = useMemo(() => (report ? sizingSweepRows(report) : []), [report]);
  const winnerDraft = useMemo(() => (report ? sizingSweepWinnerDraft(report) : null), [report]);
  const runDraft = useMemo(() => (report ? sizingSweepRunDraft(report) : null), [report]);

  if (!isSizingSweepReportMeaningful(report)) return null;
  const withdrawal = sizingSweepWithdrawal(report!);
  // Usually the objective is the mass, which has its own column.
  const showObjective = rows.some((row) => row.objectiveValue !== row.mass);

  return (
    <PanelShell
      storageKey="sizingsweep"
      title="Sizing sweep"
      summary={sizingSweepSummary(report!)}
    >
      {withdrawal && (
        <p className="wb-note is-warn">
          <strong>No value is recommended.</strong> <span>{withdrawal}</span>
        </p>
      )}
      {runDraft || winnerDraft ? (
        <div className="insp-panel-actions">
          {winnerDraft ? (
            <button
              type="button"
              className="sizing-sweep-action"
              onClick={() => onUseInChat?.(winnerDraft)}
              disabled={!onUseInChat}
              title="Put the winning value into the agent task"
            >
              Apply winner
            </button>
          ) : null}
          {runDraft ? (
            <button
              type="button"
              className="sizing-sweep-action"
              onClick={() => onUseInChat?.(runDraft)}
              disabled={!onUseInChat}
              title="Draft an approval-gated opt.sizing_sweep run with the same parameter and values"
            >
              Run again
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="sizing-sweep-table-wrap">
        <table className="sizing-sweep-table">
          <thead>
            <tr>
              <th>Value</th>
              <th>Status</th>
              {showObjective && <th>Objective</th>}
              <th>Stress</th>
              <th>Disp.</th>
              <th>Mass</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr
                key={row.rank}
                className={row.isRecommended ? "sizing-sweep-recommended" : undefined}
              >
                <td>{fmt(row.value)}</td>
                <td>
                  <span className={`sizing-sweep-status ${STATUS_CLASS[row.status] ?? "sizing-status-warn"}`}>
                    {row.status}
                  </span>
                </td>
                {showObjective && <td>{fmt(row.objectiveValue)}</td>}
                <td>{fmt(row.stress)}</td>
                <td>{fmt(row.displacement)}</td>
                <td>{fmt(row.mass)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="sizing-sweep-foot">
        Applying a value changes the model only after you approve it.
      </div>
    </PanelShell>
  );
}
