type Data = Record<string, unknown>;
type Review = Data & { status: "current" | "historical" | "incomplete" };

function record(value: unknown): Data {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Data : {};
}

function label(value: unknown) {
  return typeof value === "string" && value.trim() ? value : "unknown";
}

function quantity(value: unknown, unit = "") {
  if (typeof value !== "number" || !Number.isFinite(value)) return "unknown";
  return String(Number(value.toPrecision(5))) + unit;
}

export function readComparison(value: unknown): Review | null {
  if (value == null) return null;
  const review = record(value);
  const { status, baseline, proposals } = review;
  if (status === "incomplete") return { ...review, status };
  if ((status !== "current" && status !== "historical")
      || !Array.isArray(proposals) || record(baseline).outcome !== "baseline"
      || typeof review.review_file !== "string" || !review.review_file.trim()) {
    return { status: "incomplete", reason: "Missing or invalid review evidence." };
  }
  return { ...review, status };
}

const measures = [
  ["max_displacement", "Displacement", " mm"],
  ["max_von_mises_stress", "Von Mises stress", " MPa"],
] as const;

function solveCount(count: unknown) {
  return quantity(count) + (count === 1 ? " solve" : " solves");
}

function margin(row: Data, key: string, unit: string) {
  const bounded = record(row.bounded_margins)[key];
  const raw = record(row.margins)[key];
  if (bounded != null) return quantity(bounded, unit) + " bounded";
  return raw == null ? "unknown" : quantity(raw, unit) + " raw";
}

function uncertainty(row: Data, key: string) {
  const metrics = record(record(row.convergence).metrics);
  return quantity(record(metrics[key]).gci_fine_percent, "%");
}

function decision(row: Data, status: Review["status"]) {
  if (status === "incomplete") return "Insufficient evidence";
  switch (row.outcome) {
    case "rejected": return "Rejected";
    case "retained": return status === "historical" ? "Previously retained" : "Retained for review only";
    case "previously_retained": return "Previously retained";
    case "alternative": return status === "historical" ? "Past alternative" : "Alternative";
    default: return "Inconclusive · insufficient evidence";
  }
}

function loadSummary(setup: Data) {
  if (!Array.isArray(setup.loads)) return null;
  return setup.loads.map((item, index) => {
    const load = record(item);
    const amount = load.type === "pressure" ? quantity(load.pressure_mpa, " MPa") : quantity(load.value_n, " N");
    const direction = Array.isArray(load.direction) ? " [" + load.direction.map(v => quantity(v)).join(", ") + "]" : "";
    return <div key={index}>{label(load.target_feature)}: {amount}{direction}</div>;
  });
}

function Evidence({ file, path, row }: { file: string; path: string; row: Data }) {
  const levels = Array.isArray(row.levels) ? row.levels : [];
  return (
    <details>
      <summary>Exact evidence · {path}</summary>
      <code>{file} → edit_review.{path}</code>
      {!levels.length && <div>No grid evidence recorded</div>}
      {levels.map((level, index) => (
        <div key={index}>
          <strong>levels[{index}] · {quantity(record(level).size, " mm")} · {quantity(record(level).element_count)} elements</strong>
          <pre>{JSON.stringify(level, null, 2)}</pre>
        </div>
      ))}
    </details>
  );
}

export function EditComparison({ review }: { review: Review }) {
  const before = record(review.baseline);
  const file = label(review.review_file);
  const unit = review.unit ? " " + label(review.unit) : " (unit unknown)";
  const proposals = Array.isArray(review.proposals) ? review.proposals : [];
  const historical = review.status === "historical";
  return (
    <section className="edit-comparison" aria-label="Edit comparison">
      <strong>Edit comparison · {historical ? "Historical — not a current recommendation"
        : review.status === "current" ? "Current" : "Insufficient evidence"}</strong>
      <div>{label(review.reason)}</div>
      <div>Read only · Baseline unchanged</div>
      {review.status === "incomplete" && review.review_file != null && <code>{file}</code>}
      {review.feature_id != null && <>
        <strong>{label(review.feature_id)} · {label(review.parameter_name)}</strong>
        <div>Governing case: {label(review.case_name)}</div>
        {loadSummary(record(before.setup))}
        <div>Solves: {quantity(review.solve_count)} / {quantity(review.solve_budget)}</div>
      </>}
      {review.baseline != null && <>
        <div>Baseline: {label(before.reason)} · {solveCount(before.solve_count)}</div>
        <Evidence file={file} path="baseline" row={before} />
      </>}
      {proposals.map((proposal, index) => {
        const after = record(proposal);
        const initial = record(before.metrics).max_displacement;
        const final = record(after.metrics).max_displacement;
        const change = typeof initial === "number" && initial > 0 && typeof final === "number"
          ? (final / initial - 1) * 100 : null;
        return (
          <article key={index}>
            <strong>Proposal {index + 1} · {decision(after, review.status)}</strong>
            <div>{label(after.reason)} · {solveCount(after.solve_count)}</div>
            {after.saved_kg != null && <div>Mass saved: <strong>{quantity(after.saved_kg, " kg")} ({quantity(after.saved_percent, "%")})</strong></div>}
            {change != null && before.verified === true && after.verified === true && (
              <div>Displacement change: <strong>{change > 0 ? "+" : ""}{quantity(change, "%")}</strong></div>
            )}
            <table aria-label={`Proposal ${index + 1} against baseline`}>
              <thead><tr><th scope="col">Measure</th><th scope="col">Before</th><th scope="col">After</th></tr></thead>
              <tbody>
                <tr><th scope="row">{label(review.parameter_name)}</th><td>{quantity(before.value, unit)}</td><td>{quantity(after.value, unit)}</td></tr>
                <tr><th scope="row">Mass</th><td>{quantity(before.mass_kg, " kg")}</td><td>{quantity(after.mass_kg, " kg")}</td></tr>
              </tbody>
              {measures.map(([key, name, suffix]) => (
                <tbody key={key}>
                  <tr><th scope="rowgroup" colSpan={3}>{name} · Limit {quantity(record(review.limits)[key], suffix)}</th></tr>
                  <tr>
                    <th scope="row">Peak</th>
                    <td>{quantity(record(before.metrics)[key], suffix)}</td>
                    <td>{quantity(record(after.metrics)[key], suffix)}</td>
                  </tr>
                  <tr><th scope="row">Margin</th><td>{margin(before, key, suffix)}</td><td>{margin(after, key, suffix)}</td></tr>
                  <tr><th scope="row">Uncertainty (GCI)</th><td>{uncertainty(before, key)}</td><td>{uncertainty(after, key)}</td></tr>
                </tbody>
              ))}
            </table>
            <Evidence file={file} path={`proposals[${index}]`} row={after} />
          </article>
        );
      })}
    </section>
  );
}
