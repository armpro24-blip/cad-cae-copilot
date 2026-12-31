import { useEffect, useState } from "react";

import { usePreviousShape, useRunComparison, type RunComparisonState } from "../../app/useRunComparison";
import type { ExternalStudy } from "../../app/useExternalStudy";
import type { ProjectRecord } from "../../types";
import type { RunGeometry } from "../../app/runGeometry";
import { resultFieldLabel } from "../viewer/resultFields";

type ComparePanelProps = {
  projectId: string | null;
  runs: string[];
  /** Changes when the package may hold new results. */
  version: string;
  materials: Array<Record<string, unknown>>;
  outlineShown: boolean;
  onOutline(glb: ArrayBuffer | null): void;
};

type Row = { label: string; unit: string; before: number | null; after: number | null; digits?: number };

/** True of every ordinary before and after, so it is not a warning there. */
const EXPECTED = /predates active revision|^Equal resultant forces|^Applied resultants match/;

// The tool names the revision; what matters here is what it means for the numbers.
const inWords = (warning: string) =>
  /^Active geometry revision .* requires revalidation\.$/.test(warning) ? "These results are not confirmed for the current model." : warning;

const format = (value: number, digits = 4) =>
  Math.abs(value) >= 10_000
    ? Math.round(value).toLocaleString("en-US")
    : Number(value.toPrecision(digits)).toString();

/** Compare archived imports without replacing the active geometry. */
export function StudyComparison({ study, projects, onOpen }: {
  study?: ExternalStudy | null;
  projects: ProjectRecord[];
  onOpen(id: string): void;
}) {
  if (!study) return null;
  const before = study.previous;
  const previous = projects.find(project => project.id === before?.project_id);
  const rows = [
    { label: "Peak von Mises", key: "peak_mpa", unit: "MPa" },
    { label: "Max displacement", key: "peak_mm", unit: "mm" },
    { label: "Volume", key: "volume_mm3", unit: "mm³" },
  ] as const;
  const force = (values: number[]) => values.map(value => format(value)).join(", ");
  return (
    <section className="wb-section" aria-label="Compare imports">
      <h3><span>{before ? "Compare imports" : "Imported study"}</span></h3>
      <table className="wb-table">
        <thead>
          <tr>
            <th scope="col">Quantity</th>
            {before && <th scope="col">Before</th>}
            <th scope="col">{before ? "After" : "Value"}</th>
            {before && <th scope="col">Change</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ label, key, unit }) => (
            <tr key={key}>
              <th scope="row">{label} <small>{unit}</small></th>
              {before && <td>{format(before[key])}</td>}
              <td>{format(study[key])}</td>
              {before && <td><Change before={before[key]} after={study[key]} /></td>}
            </tr>
          ))}
          <tr>
            <th scope="row">Force XYZ <small>N</small></th>
            {before && <td>{force(before.force_n)}</td>}
            <td colSpan={before ? 2 : 1}>{force(study.force_n)}</td>
          </tr>
        </tbody>
      </table>
      {before && before.force_n.some((value, i) => value !== study.force_n[i]) &&
        <p className="wb-note is-warn">Applied forces differ.</p>}
      {before && (previous
        ? <button className="wb-button" type="button" onClick={() => onOpen(previous.id)}>Open before: {previous.name}</button>
        : <p className="wb-missing">Previous project unavailable</p>)}
    </section>
  );
}

/** Two solved runs: geometry, mass, stress, displacement and cost, side by side. */
export function ComparePanel({ projectId, runs, version, materials, outlineShown, onOutline }: ComparePanelProps) {
  const [chosen, setChosen] = useState<{ before?: string; after?: string }>({});
  useEffect(() => setChosen({}), [projectId]);
  const after = chosen.after && runs.includes(chosen.after) ? chosen.after : runs.at(-1) ?? null;
  const previous = usePreviousShape(projectId, runs, after, version);
  const before = chosen.before && runs.includes(chosen.before) ? chosen.before : previous ?? null;
  const state = useRunComparison(projectId, before, after, version);
  // An outline belongs to the pair it was opened for.
  useEffect(() => () => onOutline(null), [before, after, projectId, onOutline]);

  if (runs.length < 2) {
    return (
      <section className="wb-section">
        <h3><span>Compare runs</span></h3>
        <p className="wb-empty">
          {runs.length ? "One solved run so far. Change the model and solve again to compare." : "No solved run yet."}
        </p>
      </section>
    );
  }

  const picker = (label: string, side: "before" | "after", value: string | null) => (
    <label>
      <span>{label}</span>
      <select value={value ?? ""} onChange={(event) => setChosen({ ...chosen, [side]: event.target.value })}>
        {value === null && <option value="" />}
        {runs.map((run) => <option key={run}>{run}</option>)}
      </select>
    </label>
  );

  return (
    <section className="wb-section" aria-label="Compare runs">
      <h3><span>Compare runs</span></h3>
      <div className="wb-compare-pick">
        {picker("Before", "before", before)}
        {picker("After", "after", after)}
      </div>
      {before === after && <p className="wb-empty">Choose two different runs.</p>}
      {(state.status === "loading" || previous === undefined) && <p className="wb-empty" role="status">Reading both runs…</p>}
      {state.status === "error" && <p className="wb-note is-bad" role="alert">{state.message}</p>}
      {state.status === "ready" && (
        <Comparison state={state} materials={materials} outlineShown={outlineShown} onOutline={onOutline} />
      )}
    </section>
  );
}

function Comparison({ state, materials, outlineShown, onOutline }: {
  state: RunComparisonState;
} & Pick<ComparePanelProps, "materials" | "outlineShown" | "onOutline">) {
  const { comparison, geometry, geometryError, cost } = state as Required<Omit<RunComparisonState, "message">>;
  const volume = (side: RunGeometry | null) =>
    side?.volumes.length ? side.volumes.reduce((sum, item) => sum + item.mm3, 0) : null;
  // The setup keeps density in t/mm³ (mm-tonne-s). One material, or the split between parts is unknown.
  const density = materials.length === 1 && typeof materials[0].density === "number" && materials[0].density < 1e-6
    ? materials[0].density : null;
  const mass = (side: RunGeometry | null) => {
    const mm3 = volume(side);
    return mm3 !== null && density !== null ? mm3 * density * 1e6 : null;
  };
  const size = (side: RunGeometry | null) => side?.size?.map((value) => format(value, 4)).join("×") ?? null;

  const cases = new Set(comparison.comparison.map((row) => row.load_case_id)).size;
  const rows: Row[] = [
    { label: "Mass", unit: "g", before: mass(geometry.before), after: mass(geometry.after) },
    { label: "Volume", unit: "mm³", before: volume(geometry.before), after: volume(geometry.after) },
    ...comparison.comparison.map((row) => ({
      label: metricLabel(row.metric) + (cases > 1 && row.load_case_id ? `, ${row.load_case_id}` : ""),
      unit: row.unit ?? "", before: row.before, after: row.after,
    })),
    { label: "Solve time", unit: "s", before: cost.before.seconds, after: cost.after.seconds, digits: 3 },
    { label: "Elements", unit: "", before: cost.before.elements, after: cost.after.elements },
  ];
  const expected = comparison.warnings.filter((warning) => EXPECTED.test(warning));
  const missing = <span className="wb-missing">not recorded</span>;
  const noGeometry = geometryError ? <span className="wb-missing">not read</span> : missing;
  const geometric = (row: Row) => row.label === "Mass" || row.label === "Volume" ? noGeometry : missing;

  return (
    <>
      {comparison.geometry_changed === false && (
        <p className="wb-note is-warn">Both runs solved the same geometry, so this is not a before and after.</p>
      )}
      {comparison.geometry_changed === null && (
        <p className="wb-note is-warn">A run does not record its geometry, so whether the model changed is unknown.</p>
      )}
      {geometryError && <p className="wb-note is-bad" role="alert">The geometry of a run could not be read: {geometryError}</p>}
      {comparison.warnings.filter((warning) => !EXPECTED.test(warning)).map((warning) => (
        <p className="wb-note is-warn" key={warning}>{inWords(warning)}</p>
      ))}
      <table className="wb-table">
        <thead>
          <tr><th scope="col">Quantity</th><th scope="col">Before</th><th scope="col">After</th><th scope="col">Change</th></tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Size <small>mm</small></th>
            <td>{size(geometry.before) ?? noGeometry}</td>
            <td>{size(geometry.after) ?? noGeometry}</td>
            <td />
          </tr>
          {rows.map((row) => (
            <tr key={row.label}>
              <th scope="row"><span>{row.label}</span> <small>{row.unit}</small></th>
              <td>{row.before === null ? geometric(row) : format(row.before, row.digits)}</td>
              <td>{row.after === null ? geometric(row) : format(row.after, row.digits)}</td>
              <td><Change before={row.before} after={row.after} /></td>
            </tr>
          ))}
        </tbody>
      </table>
      <button
        type="button"
        className="wb-button"
        aria-pressed={outlineShown}
        disabled={!geometry.before?.glb}
        title={geometry.before?.glb ? `From ${geometry.before.source}` : "No CAD snapshot records the geometry of this run"}
        onClick={() => onOutline(outlineShown ? null : geometry.before!.glb)}
      >
        {outlineShown ? "Hide the earlier shape" : "Outline the earlier shape in 3D"}
      </button>
      {expected.length > 0 && (
        <details className="wb-more">
          <summary>How the two runs were matched</summary>
          {expected.map((note) => <p className="wb-hint" key={note}>{note}</p>)}
        </details>
      )}
      <p className="wb-hint">
        Each run's peak may sit at a different place. The colours in 3D show the latest run only.
        {density !== null && " Mass uses the current material for both runs."}
      </p>
    </>
  );
}

function Change({ before, after }: { before: number | null; after: number | null }) {
  if (before === null || after === null || before === 0) return null;
  const percent = ((after - before) / Math.abs(before)) * 100;
  if (Math.abs(percent) < 0.05) return <span>0%</span>;
  return <span>{percent > 0 ? "+" : "−"}{Math.abs(percent).toFixed(1)}%</span>;
}

function metricLabel(metric: string): string {
  if (metric === "max_von_mises_stress") return "Peak von Mises stress";
  if (metric === "max_displacement") return "Max displacement";
  return resultFieldLabel(metric);
}
