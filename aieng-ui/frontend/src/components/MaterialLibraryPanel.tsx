import { useCallback, useEffect, useMemo, useState } from "react";

import { api } from "../api";
import { humanizeApiError } from "../app/apiError";
import {
  ALL_PARTS_TARGET,
  assignmentTargets,
  materialAssignmentDraft,
} from "../app/materialAssignment";
import type { Material, MaterialComparison } from "../types/materials";
import { MaterialCard } from "./MaterialCard";

type MaterialLibraryPanelProps = {
  projectId?: string | null;
  /** Named parts of the current project — assignment targets (besides "all"). */
  parts?: string[];
  onAssignMaterial?: (materialName: string) => void;
  /** Put a material assignment into the agent task (#225). */
  onApplyAssignment?: (draft: string) => void;
};

export function MaterialLibraryPanel({
  projectId,
  parts,
  onAssignMaterial,
  onApplyAssignment,
}: MaterialLibraryPanelProps) {
  const [materials, setMaterials] = useState<Material[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [activeCategory, setActiveCategory] = useState<string>("All");
  const [compareNames, setCompareNames] = useState<string[]>([]);
  const [comparison, setComparison] = useState<MaterialComparison | null>(null);
  const [comparing, setComparing] = useState(false);
  const [selectedMaterial, setSelectedMaterial] = useState<string | null>(null);
  const [assignTarget, setAssignTarget] = useState<string>(ALL_PARTS_TARGET);
  const [fetchedParts, setFetchedParts] = useState<string[]>([]);
  // Named parts come from the prop (tests) or, in the live app, the project's
  // geometry report (its part_boxes are keyed by named part).
  useEffect(() => {
    if (parts || !projectId) return;
    let cancelled = false;
    api
      .getGeometryReport(projectId)
      .then((data) => {
        if (!cancelled) setFetchedParts(Object.keys(data?.part_boxes ?? {}));
      })
      .catch(() => {
        if (!cancelled) setFetchedParts([]);
      });
    return () => {
      cancelled = true;
    };
  }, [parts, projectId]);
  const targets = useMemo(() => assignmentTargets(parts ?? fetchedParts), [parts, fetchedParts]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .listMaterials()
      .then((data) => {
        if (!cancelled) setMaterials(data);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const categories = useMemo(() => {
    const set = new Set(materials.map((m) => m.category));
    return ["All", ...Array.from(set)];
  }, [materials]);

  const filtered = useMemo(() => {
    return materials.filter((m) => {
      const matchesCategory = activeCategory === "All" || m.category === activeCategory;
      const q = query.trim().toLowerCase();
      const matchesQuery =
        !q ||
        m.name.toLowerCase().includes(q) ||
        m.category.toLowerCase().includes(q) ||
        (m.description ?? "").toLowerCase().includes(q);
      return matchesCategory && matchesQuery;
    });
  }, [materials, activeCategory, query]);

  const toggleCompare = useCallback((material: Material) => {
    setCompareNames((prev) => {
      const exists = prev.includes(material.name);
      if (exists) return prev.filter((n) => n !== material.name);
      if (prev.length >= 3) return prev;
      return [...prev, material.name];
    });
    setComparison(null);
  }, []);

  const runCompare = useCallback(async () => {
    if (compareNames.length < 2) return;
    setComparing(true);
    setError(null);
    try {
      const result = await api.compareMaterials(compareNames);
      setComparison(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setComparing(false);
    }
  }, [compareNames]);

  const chosen = compareNames.join(", ");
  return (
    <section className="material-library-panel" aria-label="Material library">
      <h3>Materials</h3>
      <div className="lib-filter">
        <input type="search" aria-label="Search materials" placeholder="Search" value={query} onChange={(e) => setQuery(e.target.value)} />
        <select aria-label="Material category" value={activeCategory} onChange={(e) => setActiveCategory(e.target.value)}>
          {categories.map((cat) => <option key={cat} value={cat}>{cat === "All" ? "All categories" : cat}</option>)}
        </select>
      </div>

      {error && <p className="wb-note is-bad" role="alert">{humanizeApiError(error, "Couldn't load the material library.")}</p>}

      {compareNames.length > 0 && (
        <div className="lib-compare">
          <span className="wb-hint">{compareNames.length < 2 ? `Add another material to compare with ${chosen}.` : chosen}</span>
          <button type="button" className="wb-button" disabled={compareNames.length < 2 || comparing} onClick={() => void runCompare()}>
            {comparing ? "Comparing…" : "Compare"}
          </button>
          <button type="button" className="wb-link" onClick={() => { setCompareNames([]); setComparison(null); }}>Clear</button>
        </div>
      )}
      {comparison && (
        <div className="lib-table-wrap">
          <table className="lib-table">
            <thead>
              <tr><th>Property</th>{comparison.materials.map((m) => <th key={m.name}>{m.name}</th>)}</tr>
            </thead>
            <tbody>
              {comparison.differences.map((diff) => (
                <tr key={diff.property}>
                  <td>{diff.property}{diff.unit ? <small> {diff.unit}</small> : null}</td>
                  {comparison.materials.map((m) => <td key={m.name}>{diff.values[m.name]?.toLocaleString("en-US") ?? "—"}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {loading ? <p className="wb-empty">Loading materials…</p> : (
        <>
          <div className="lib-row-head is-columns" aria-hidden><span>Name</span><span>Yield, MPa</span><span>Density, kg/m³</span></div>
          <ul className="lib-list">
            {filtered.map((m) => (
              <MaterialCard
                key={m.name}
                material={m}
                selected={selectedMaterial === m.name}
                onSelect={(mat) => {
                  setSelectedMaterial(selectedMaterial === mat.name ? null : mat.name);
                  onAssignMaterial?.(mat.name);
                }}
              >
                <div className="lib-actions" role="group" aria-label="Assign material">
                  <select aria-label="Assignment target" value={assignTarget} onChange={(e) => setAssignTarget(e.target.value)}>
                    {targets.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                  </select>
                  <button
                    type="button"
                    className="wb-button"
                    disabled={!onApplyAssignment}
                    onClick={() => {
                      const draft = materialAssignmentDraft(m.name, assignTarget);
                      if (draft) onApplyAssignment?.(draft);
                    }}
                    title={onApplyAssignment ? "Put this assignment into the agent task" : "Open a project to assign a material"}
                  >
                    Assign
                  </button>
                  <button
                    type="button"
                    className="wb-link"
                    disabled={!compareNames.includes(m.name) && compareNames.length >= 3}
                    onClick={() => toggleCompare(m)}
                  >
                    {compareNames.includes(m.name) ? "Remove from comparison" : "Compare"}
                  </button>
                </div>
              </MaterialCard>
            ))}
          </ul>
          {filtered.length === 0 && !error && <p className="wb-empty">No materials match your search.</p>}
        </>
      )}
    </section>
  );
}
