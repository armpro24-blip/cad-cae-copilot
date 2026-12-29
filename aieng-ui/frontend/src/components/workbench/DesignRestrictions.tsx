type Props = {
  regions?: Record<string, unknown>[];
  features: unknown;
  expanded: boolean;
};

function featureLabel(id: string, features: unknown) {
  const matches = Array.isArray(features) ? features.filter(feature => feature?.id === id) : [];
  if (matches.length !== 1) return id;
  const { name, parameters } = matches[0];
  const label = typeof name === "string" && name.trim() && name !== id ? `${name} (${id})` : id;
  const xy = parameters?.center_xy_mm;
  return Array.isArray(xy) && xy.length === 2 && xy.every(Number.isFinite)
    ? `${label} · XY (${xy.join(", ")}) mm` : label;
}

/** Show package declarations, never inferred permissions or live face selections. */
export function DesignRestrictions({ regions, features, expanded }: Props) {
  const rules = regions?.flatMap((region, index) => {
    if (region?.source !== "ai/protected_regions.json") return [];
    const { feature_id, reason, forbidden_operations } = region;
    if (typeof feature_id !== "string" || typeof reason !== "string" || !Array.isArray(forbidden_operations)
      || !forbidden_operations.every(op => typeof op === "string")) return [];
    return (
      <div className="wb-field" key={index} data-i18n-skip>
        <strong>{featureLabel(feature_id, features)}</strong>
        <span>Prohibited: {forbidden_operations.join(", ") || "not listed"}</span>
        <span>{reason}</span>
      </div>
    );
  });
  if (!rules?.length) return null;

  return (
    <details className="wb-more" open={expanded} style={{ overflow: "auto", maxHeight: expanded ? "100%" : "40%" }}>
      <summary style={{ padding: "10px 12px" }}>Design restrictions ({rules.length})</summary>
      <section className="wb-section" style={{ overflowWrap: "anywhere" }}>
        <p className="wb-note">Project declarations, not CAD locks or edit approvals.</p>
        {rules}
      </section>
    </details>
  );
}
