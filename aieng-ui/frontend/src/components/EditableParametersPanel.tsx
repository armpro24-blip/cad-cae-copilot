import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  dimensionName, dimensionUnit, formatNumber, formatRange, groupParameters, parameterEditWarning,
} from "../app/editableParameters";
import { PanelShell } from "./PanelShell";
import type { EditableParameter } from "../types";

type EditableParametersPanelProps = {
  parameters: EditableParameter[];
  /** Open the change proposal for review; nothing is applied from this list. */
  onPreview(param: EditableParameter, value: number): void;
  /** The change under review, shown below its dimension. */
  review?: { param: EditableParameter; card: ReactNode } | null;
  /** The value under review was typed over. */
  onReviewOutdated?(): void;
};

const keyOf = (param: EditableParameter) => `${param.feature_id ?? "f"}:${param.parameter_name}:${param.cad_parameter_name}`;

/**
 * Type a new value and review the change. Out-of-range and shared constants get
 * a non-blocking warning; the edit itself is applied from the proposal.
 */
export function EditableParametersPanel({ parameters, onPreview, review, onReviewOutdated }: EditableParametersPanelProps) {
  const groups = useMemo(() => groupParameters(parameters ?? []), [parameters]);
  if (!groups.length) return null;

  return (
    <PanelShell
      storageKey="editparams"
      title="Edit dimensions"
      status={<span className="editparams-count">{parameters.length}</span>}
    >
      {groups.map((group) => (
        <div key={group.title} className="editparams-group">
          {(groups.length > 1 || !group.isPart) && (
            <div className="editparams-scope" data-i18n-skip={group.isPart || undefined}>{group.title}</div>
          )}
          {group.parameters.map((param) => (
            <ParameterRow
              key={keyOf(param)}
              param={param}
              onPreview={onPreview}
              card={review && keyOf(review.param) === keyOf(param) ? review.card : null}
              onReviewOutdated={onReviewOutdated}
            />
          ))}
        </div>
      ))}
    </PanelShell>
  );
}

function ParameterRow({ param, onPreview, card, onReviewOutdated }: {
  param: EditableParameter;
  onPreview(param: EditableParameter, value: number): void;
  card: ReactNode;
  onReviewOutdated?(): void;
}) {
  const [value, setValue] = useState<string>(formatNumber(param.current_value));
  // An applied edit arrives as a new current value.
  useEffect(() => setValue(formatNumber(param.current_value)), [param.current_value]);
  const range = formatRange(param.min_value, param.max_value);
  const numeric = Number(value);
  const isNumber = value.trim() !== "" && Number.isFinite(numeric);
  const changed = isNumber && numeric !== param.current_value;
  const warning = changed ? parameterEditWarning(param, numeric) : null;
  const name = dimensionName(param);

  return (
    <div className="ep-row">
      <form
        className="ep-row-main"
        onSubmit={(event) => {
          event.preventDefault();
          if (changed) onPreview(param, numeric);
        }}
      >
        <span className="ep-name" title={param.cad_parameter_name}>{name}</span>
        {changed && !card && <button type="submit" className="wb-button">Review</button>}
        <input
          type="number"
          className="ep-input"
          value={value}
          step="any"
          title={range}
          aria-label={`New value for ${name}`}
          onChange={(event) => {
            setValue(event.target.value);
            if (card) onReviewOutdated?.();
          }}
        />
        <small className="ep-unit">{dimensionUnit(param)}</small>
      </form>
      {warning && <span className="ep-warning" role="note">{warning}</span>}
      {card}
    </div>
  );
}
