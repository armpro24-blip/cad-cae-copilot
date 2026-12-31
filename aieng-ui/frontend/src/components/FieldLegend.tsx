import { useEffect, useState } from "react";

import type { FieldOverlayConfig, SolverFieldDescriptor } from "../types";
import {
  colormapCssGradient,
  effectiveFieldRange,
  FIELD_COLORMAPS,
} from "./viewer/fieldColors";
import { formatFieldValue, hasVtuScalars, legendTicks, resultFieldLabel } from "./viewer/resultFields";

type FieldLegendProps = {
  descriptor: SolverFieldDescriptor | null;
  config?: FieldOverlayConfig | null;
  warning?: string;
  /** Ask for a new solve. Left out when none can be asked for. */
  onSolveAgain?(): void;
  onChange?(config: FieldOverlayConfig | null): void;
};

function valueToInputString(value: number | null | undefined): string {
  if (value === undefined || value === null || !Number.isFinite(value)) return "";
  return value.toString();
}

function parseNumberInput(raw: string): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  const parsed = parseFloat(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

// Interactive color legend for the active result field. Mirrors the mapping
// applied by `applyFieldColors` so the user sees exactly what the mesh shows.
export function FieldLegend({ descriptor, config, warning, onSolveAgain, onChange }: FieldLegendProps) {
  if (!descriptor) return null;
  const label = resultFieldLabel(descriptor.field_name);
  const unit = descriptor.unit ?? "";
  const hasRealData =
    hasVtuScalars(descriptor) ||
    (descriptor.source === "frd" && Array.isArray(descriptor.values) && descriptor.values.length > 0);

  if (!hasRealData) {
    return (
      <div className="viewer-legend">
        <strong>{label}</strong>
        <span className="wb-missing">No solver result for this field.</span>
      </div>
    );
  }

  const effectiveRange = effectiveFieldRange(descriptor.min_value, descriptor.max_value, config);
  const ticks = legendTicks(effectiveRange.min, effectiveRange.max, 5).reverse();
  const gradient = colormapCssGradient(config?.colormap ?? descriptor.colormap, config?.bands);
  const isIsolating = config?.thresholdMin !== undefined && config.thresholdMin !== null;

  return (
    <div className="viewer-legend">
      <strong>{label} <small>{unit}</small></strong>
      {warning && (
        <div className="viewer-legend-warning">
          <p>{warning}</p>
          {onSolveAgain && <button type="button" className="wb-link" onClick={onSolveAgain}>Solve again…</button>}
        </div>
      )}
      <div className="viewer-legend-scale">
        <div aria-hidden className="viewer-legend-bar" style={{ background: gradient }}>
          {isIsolating ? (
            <ThresholdLine value={config.thresholdMin!} min={effectiveRange.min} max={effectiveRange.max} />
          ) : null}
        </div>
        <div className="viewer-legend-ticks">
          {ticks.map((tick, index) => <span key={index}>{formatFieldValue(tick)}</span>)}
        </div>
      </div>
      <details>
        <summary>Adjust</summary>
        <ControlRow label="Colormap">
          <select
            value={config?.colormap ?? descriptor.colormap ?? "thermal"}
            onChange={(e) => onChange?.({ ...config, colormap: e.target.value })}
          >
            {FIELD_COLORMAPS.map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
        </ControlRow>
        <ControlRow label="Range">
          <RangeInputs descriptor={descriptor} config={config} onChange={onChange} />
        </ControlRow>
        <ControlRow label="Bands">
          <input
            type="number"
            min={2}
            value={config?.bands ?? ""}
            placeholder="cont."
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              const bands = Number.isFinite(parsed) && parsed >= 2 ? parsed : null;
              onChange?.({ ...config, bands });
            }}
            title="Number of discrete contour bands; leave empty for continuous"
          />
        </ControlRow>
        <ControlRow label="Isolate">
          <ThresholdInput descriptor={descriptor} config={config} onChange={onChange} />
        </ControlRow>
        <button type="button" onClick={() => onChange?.(null)} title="Reset range, colormap, bands, and threshold">Reset</button>
      </details>
    </div>
  );
}

function ControlRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="viewer-legend-row">
      <span>{label}</span>
      {children}
    </div>
  );
}

function RangeInputs({
  descriptor,
  config,
  onChange,
}: {
  descriptor: SolverFieldDescriptor;
  config?: FieldOverlayConfig | null;
  onChange?(config: FieldOverlayConfig | null): void;
}) {
  const [minRaw, setMinRaw] = useState(valueToInputString(config?.clampMin));
  const [maxRaw, setMaxRaw] = useState(valueToInputString(config?.clampMax));

  useEffect(() => {
    setMinRaw(valueToInputString(config?.clampMin));
    setMaxRaw(valueToInputString(config?.clampMax));
  }, [config?.clampMin, config?.clampMax]);

  const commit = () => {
    const min = parseNumberInput(minRaw);
    const max = parseNumberInput(maxRaw);
    if (min !== null && max !== null && min > max) {
      // Invalid range: fall back to auto rather than inventing an inverted scale.
      onChange?.({ ...config, clampMin: null, clampMax: null });
      return;
    }
    const next: FieldOverlayConfig = {
      ...config,
      clampMin: min === null || min === descriptor.min_value ? null : min,
      clampMax: max === null || max === descriptor.max_value ? null : max,
    };
    onChange?.(next);
  };

  return (
    <>
      <input
        type="number"
        value={minRaw}
        onChange={(e) => setMinRaw(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
        placeholder={formatFieldValue(descriptor.min_value, undefined)}
        title="Manual minimum; empty = auto"
      />
      <span>–</span>
      <input
        type="number"
        value={maxRaw}
        onChange={(e) => setMaxRaw(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
        placeholder={formatFieldValue(descriptor.max_value, undefined)}
        title="Manual maximum; empty = auto"
      />
    </>
  );
}

function ThresholdInput({
  descriptor,
  config,
  onChange,
}: {
  descriptor: SolverFieldDescriptor;
  config?: FieldOverlayConfig | null;
  onChange?(config: FieldOverlayConfig | null): void;
}) {
  const [raw, setRaw] = useState(valueToInputString(config?.thresholdMin));

  useEffect(() => {
    setRaw(valueToInputString(config?.thresholdMin));
  }, [config?.thresholdMin]);

  const enabled = config?.thresholdMin !== undefined && config.thresholdMin !== null;

  const commit = () => {
    const value = parseNumberInput(raw);
    if (value === null) {
      const { thresholdMin: _, ...rest } = config ?? {};
      onChange?.(rest);
      return;
    }
    onChange?.({ ...config, thresholdMin: value });
  };

  return (
    <>
      <input
        type="checkbox"
        checked={enabled}
        onChange={(e) => {
          if (e.target.checked) {
            const fallback = config?.thresholdMin ?? descriptor.min_value;
            onChange?.({ ...config, thresholdMin: fallback });
          } else {
            const { thresholdMin: _, ...rest } = config ?? {};
            onChange?.(rest);
          }
        }}
        title="Hide values below the threshold"
      />
      <input
        type="number"
        value={raw}
        onChange={(e) => setRaw(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
        disabled={!enabled}
        title="Values below this number are masked in grey"
      />
      <span>{enabled ? ">" : "off"}</span>
    </>
  );
}

function ThresholdLine({
  value,
  min,
  max,
}: {
  value: number;
  min: number;
  max: number;
}) {
  if (max <= min) return null;
  const t = Math.max(0, Math.min(1, (value - min) / (max - min)));
  const bottom = `${t * 100}%`;
  return (
    <div
      style={{
        position: "absolute",
        left: 0,
        right: 0,
        bottom,
        height: 1,
        borderTop: "1px dashed rgba(255,255,255,0.85)",
        pointerEvents: "none",
      }}
      title={`Isolate >= ${value}`}
    />
  );
}
