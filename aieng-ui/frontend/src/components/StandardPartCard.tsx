import type { StandardPartSpec } from "../types/standards";

type StandardPartCardProps = {
  spec: StandardPartSpec;
  selectedPreset?: string | null;
  onPresetSelect?: (presetName: string) => void;
  onInsert?: (params: Record<string, number>) => void;
  onParameterChange?: (key: string, value: number) => void;
  currentParameters?: Record<string, number>;
};

export function StandardPartCard({
  spec,
  selectedPreset,
  onPresetSelect,
  onInsert,
  onParameterChange,
  currentParameters,
}: StandardPartCardProps) {
  const params = currentParameters ?? spec.defaultParameters;

  return (
    <details className="lib-part">
      <summary>{spec.partType.replace(/_/g, " ")}</summary>
      <div className="lib-row-body">
        {spec.description && <p>{spec.description}</p>}
        {spec.standardReference && <p>{spec.standardReference}</p>}
        {spec.presets.length > 0 && (
          <label className="wb-field">
            <span>Size</span>
            <select value={selectedPreset ?? ""} onChange={(e) => onPresetSelect?.(e.target.value)}>
              <option value="" disabled>Choose a standard size</option>
              {spec.presets.map((preset) => <option key={preset.name} value={preset.name}>{preset.displayName}</option>)}
            </select>
          </label>
        )}
        <div className="lib-params">
          {Object.entries(params).map(([key, value]) => (
            <label key={key} className="wb-field">
              <span>{spec.parameterDescriptions?.[key] ?? key}{spec.parameterUnits[key] ? `, ${spec.parameterUnits[key]}` : ""}</span>
              <input type="number" step="any" value={value} onChange={(e) => onParameterChange?.(key, parseFloat(e.target.value))} />
            </label>
          ))}
        </div>
        {onInsert && <button type="button" className="wb-button" onClick={() => onInsert(params)}>Insert into project</button>}
      </div>
    </details>
  );
}
