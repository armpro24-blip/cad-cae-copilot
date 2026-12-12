import { useEffect, useState } from "react";

import { api } from "../api";
import { shapeOptimizationStudy, type OptimizationStudy } from "./optimizationStudy";
import { shapeOptimizationConvergence, type OptimizationConvergence } from "./optimizationConvergence";
import { shapeSurrogateProposals, type SurrogateProposals } from "./surrogatePredictions";

type UseOptimizationStudyArgs = {
  selectedId: string | null;
  /** Re-fetch when the project's geometry or study state may have changed. */
  geometryVersion?: string | null;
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
 * Loads study, surrogate and convergence models from one design-study summary.
 * Missing or malformed artifacts retain the panel's empty-model fallbacks.
 */
export function useOptimizationStudy({ selectedId, geometryVersion = null }: UseOptimizationStudyArgs) {
  const [study, setStudy] = useState<OptimizationStudy | null>(null);
  const [surrogate, setSurrogate] = useState<SurrogateProposals | null>(null);
  const [convergence, setConvergence] = useState<OptimizationConvergence | null>(null);
  const [projectId, setProjectId] = useState(selectedId);

  // Reset before committing children, not in an effect after they see old models.
  if (projectId !== selectedId) {
    setProjectId(selectedId);
    setStudy(null);
    setSurrogate(null);
    setConvergence(null);
  }

  useEffect(() => {
    const controller = new AbortController();
    if (!selectedId) return;

    void (async () => {
      let summary: unknown = null;
      try {
        summary = await api.getDesignStudySummary(selectedId, controller.signal);
      } catch {
        // Keep the existing empty-model fallback for unavailable summaries.
      }

      if (controller.signal.aborted) return;

      try {
        const ranking = reportFromSummary(summary, "ranking");
        const recommendation = reportFromSummary(summary, "recommendation");
        const report = reportFromSummary(summary, "report");

        const shaped = shapeOptimizationStudy(ranking, recommendation, report);
        setStudy(shaped.has_study ? shaped : null);

        const shapedSurrogate = shapeSurrogateProposals(reportFromSummary(summary, "surrogate"));
        setSurrogate(shapedSurrogate.hasProposals ? shapedSurrogate : null);
      } catch {
        setStudy(null);
        setSurrogate(null);
      }

      // Convergence must remain independent of study/surrogate projection failures.
      try {
        setConvergence(shapeOptimizationConvergence(reportFromSummary(summary, "convergence")));
      } catch {
        setConvergence(null);
      }
    })();

    return () => {
      controller.abort();
    };
  }, [selectedId, geometryVersion]);

  return { optimizationStudy: study, surrogateProposals: surrogate, optimizationConvergence: convergence };
}
