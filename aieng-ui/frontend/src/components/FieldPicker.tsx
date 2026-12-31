import { RESULT_FIELD_GROUPS } from "./viewer/resultFields";

type FieldPickerProps = {
  value: string; // canonical field name, or "" for no overlay
  onChange(name: string): void;
  disabled?: boolean;
  linked?: boolean;
};

// Post-processing result-field selector — grouped like a CAE post-processor
// (Stress / Principal / Displacement / Safety). Drives which field is painted.
export function FieldPicker({ value, onChange, disabled, linked }: FieldPickerProps) {
  return (
    <select aria-label="Result field" title="Result field" value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
      <option value="">None (geometry)</option>
      {linked ? (
        <>
          <option value="von_mises">Von Mises (MPa)</option>
          <option value="disp_magnitude">Displacement magnitude (mm)</option>
        </>
      ) : RESULT_FIELD_GROUPS.map((group) => (
        <optgroup key={group.group} label={group.group}>
          {group.fields.map((field) => (
            <option key={field.name} value={field.name}>
              {field.label}
              {field.unit ? ` (${field.unit})` : ""}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}
