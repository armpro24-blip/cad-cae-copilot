import { useMemo } from "react";

import {
  isSizingSweepReportMeaningful,
  sizingSweepRows,
  sizingSweepSummary,
  sizingSweepWithdrawal,
} from "../app/sizingSweepReport";
import type { SizingSweepReport } from "../types";
import { PanelShell } from "./PanelShell";

type SizingSweepPanelProps = {
  report: SizingSweepReport | null;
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

export function SizingSweepPanel({ report }: SizingSweepPanelProps) {
  const rows = useMemo(() => (report ? sizingSweepRows(report) : []), [report]);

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
        Ask your agent to use a value. The model changes only after you approve it.
      </div>
    </PanelShell>
  );
}
