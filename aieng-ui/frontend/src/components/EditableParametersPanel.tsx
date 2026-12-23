import { useEffect, useMemo, useState } from "react";
import { SlidersHorizontal } from "lucide-react";

import {
  formatNumber,
  formatRange,
  groupParametersByScope,
  parameterEditWarning,
  SCOPE_HINT,
  SCOPE_LABEL,
  type ParameterScope,
} from "../app/editableParameters";
import { PanelShell } from "./PanelShell";
import type { EditableParameter } from "../types";

type EditableParametersPanelProps = {
  parameters: EditableParameter[];
  /** Open the change proposal for review; nothing is applied from this list. */
  onPreview(param: EditableParameter, value: number): void;
};

/**
 * Type a new value and review the change. Out-of-range and shared constants get
 * a non-blocking warning; the edit itself is applied from the proposal.
 */
export function EditableParametersPanel({ parameters, onPreview }: EditableParametersPanelProps) {
  const safeParameters = parameters ?? [];
  const groups = useMemo(() => groupParametersByScope(safeParameters), [safeParameters]);

  if (!safeParameters.length) return null;

  return (
    <PanelShell
      storageKey="editparams"
      title="Edit dimensions"
      icon={<SlidersHorizontal className="h-4 w-4" aria-hidden="true" />}
      status={<span className="editparams-count">{safeParameters.length}</span>}
      summary={`${safeParameters.length} editable`}
    >
      {groups.map((group) => (
        <div key={group.scope} className="editparams-group">
          {groups.length > 1 || group.scope !== "local" ? (
            <div
              className={`editparams-scope editparams-scope-${group.scope as ParameterScope}`}
              title={SCOPE_HINT[group.scope]}
            >
              {SCOPE_LABEL[group.scope]}
              <span className="editparams-scope-count">{group.parameters.length}</span>
            </div>
          ) : null}

          {group.parameters.map((param: EditableParameter) => (
            <ParameterRow
              key={`${param.feature_id ?? "f"}:${param.parameter_name}`}
              param={param}
              onPreview={onPreview}
            />
          ))}
        </div>
      ))}
    </PanelShell>
  );
}

function ParameterRow({ param, onPreview }: {
  param: EditableParameter;
  onPreview(param: EditableParameter, value: number): void;
}) {
  const [value, setValue] = useState<string>(formatNumber(param.current_value));
  // An applied edit arrives as a new current value.
  useEffect(() => setValue(formatNumber(param.current_value)), [param.current_value]);
  const range = formatRange(param.min_value, param.max_value);
  const numeric = Number(value);
  const isNumber = value.trim() !== "" && Number.isFinite(numeric);
  const changed = isNumber && numeric !== param.current_value;
  const warning = isNumber ? parameterEditWarning(param, numeric) : null;

  return (
    <form
      className="ep-row"
      onSubmit={(event) => {
        event.preventDefault();
        if (changed) onPreview(param, numeric);
      }}
    >
      <div className="ep-row-main">
        <span className="ep-name" title={`${param.parameter_name} (constant ${param.cad_parameter_name})`}>
          {param.parameter_name.replace(/_/g, " ")}
          <small>{[param.feature_name, range].filter(Boolean).join(" · ")}</small>
        </span>
        <input
          type="number"
          className="ep-input"
          value={value}
          step="any"
          aria-label={`New value for ${param.parameter_name}`}
          onChange={(event) => setValue(event.target.value)}
        />
        <button type="submit" className="wb-button" disabled={!changed}>Review</button>
      </div>
      {changed && warning ? <span className="ep-warning" role="note">{warning}</span> : null}
    </form>
  );
}
