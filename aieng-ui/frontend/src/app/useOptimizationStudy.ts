import { useEffect, useMemo, useState } from "react";

import { api } from "../api";
import { shapeOptimizationStudy, type OptimizationStudy } from "./optimizationStudy";
import { shapeOptimizationConvergence, type OptimizationConvergence } from "./optimizationConvergence";

type UseOptimizationStudyArgs = {
  selectedId: string | null;
  /** Re-fetch when the project's geometry or study state may have changed. */
  geometryVersion?: string | null;
  reviewRevision?: number;
};

function reportFromSummary(summary: unknown, key: string): unknown {
  if (!summary || typeof summary !== "object") return null;
  const artifacts = (summary as { artifacts?: unknown }).artifacts;
  if (!artifacts || typeof artifacts !== "object") return null;
  const entry = (artifacts as Record<string, unknown>)[key];
  if (!entry || typeof entry !== "object") return null;
  return (entry as { report?: unknown }).report ?? null;
}

/**
 * Loads study and convergence models from one design-study summary.
 * Missing or malformed artifacts retain the panel's empty-model fallbacks.
 */
export function useOptimizationStudy({ selectedId, geometryVersion = null, reviewRevision = 0 }: UseOptimizationStudyArgs) {
  // Unlike legacy charts, a decision must disappear immediately during refresh.
  const request = useMemo(() => ({ selectedId, geometryVersion, reviewRevision }), [selectedId, geometryVersion, reviewRevision]);
  const [comparison, setComparison] = useState<{ request: typeof request; data: unknown } | null>(null);
  const [study, setStudy] = useState<OptimizationStudy | null>(null);
  const [convergence, setConvergence] = useState<OptimizationConvergence | null>(null);
  const [projectId, setProjectId] = useState(selectedId);

  // Reset before committing children, not in an effect after they see old models.
  if (projectId !== selectedId) {
    setProjectId(selectedId);
    setStudy(null);
    setConvergence(null);
  }

  useEffect(() => {
    const controller = new AbortController();
    if (!selectedId) return;

    void (async () => {
      let summary: Record<string, unknown> | null = null;
      try {
        summary = await api.getDesignStudySummary(selectedId, controller.signal);
      } catch {
        // Keep the existing empty-model fallback for unavailable summaries.
      }

      if (controller.signal.aborted) return;
      setComparison({ request, data: summary?.edit_comparison ?? null });

      try {
        const ranking = reportFromSummary(summary, "ranking");
        const recommendation = reportFromSummary(summary, "recommendation");
        const report = reportFromSummary(summary, "report");

        const shaped = shapeOptimizationStudy(ranking, recommendation, report);
        setStudy(shaped.has_study ? shaped : null);
      } catch {
        setStudy(null);
      }

      // Convergence must remain independent of study projection failures.
      try {
        setConvergence(shapeOptimizationConvergence(reportFromSummary(summary, "convergence")));
      } catch {
        setConvergence(null);
      }
    })();

    return () => {
      controller.abort();
    };
  }, [selectedId, request]);

  return {
    optimizationStudy: study,
    optimizationConvergence: convergence,
    editComparison: comparison?.request === request ? comparison.data : null,
  };
}
