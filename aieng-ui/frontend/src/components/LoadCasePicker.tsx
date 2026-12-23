type LoadCaseOption = {
  id: string;
  name?: string | null;
  type?: string | null;
};

type LoadCasePickerProps = {
  value: string | null;
  loadCases: LoadCaseOption[];
  onChange(id: string): void;
};

// Load-case / analysis-step selector for multi-step CAE results (modal modes,
// buckling eigenvectors, multi-step static analyses, etc.).
export function LoadCasePicker({ value, loadCases, onChange }: LoadCasePickerProps) {
  return (
    <select aria-label="Load case" title="Load case" value={value ?? ""} onChange={(event) => onChange(event.target.value)}>
      {loadCases.map((item) => (
        <option key={item.id} value={item.id}>
          {item.name || item.id}
          {item.type ? ` · ${item.type}` : ""}
        </option>
      ))}
    </select>
  );
}
