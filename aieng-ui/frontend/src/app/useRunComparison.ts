import { useEffect, useState } from "react";

import { api } from "../api";
import type { RunComparison } from "../types";
import { loadRunGeometry, type RunGeometry } from "./runGeometry";

export type RunCost = { seconds: number | null; elements: number | null };
export type RunComparisonState = {
  status: "idle" | "loading" | "ready" | "error";
  message?: string;
  comparison?: RunComparison;
  geometry?: { before: RunGeometry | null; after: RunGeometry | null };
  /** Geometry that exists but could not be read, as opposed to not recorded. */
  geometryError?: string | null;
  cost?: { before: RunCost; after: RunCost };
};

/**
 * The latest run before `after` that solved another shape, so the comparison opens on a design change
 * rather than on a mesh refinement. Undefined while looking; the run just before when none differs.
 */
export function usePreviousShape(projectId: string | null, runs: string[], after: string | null, version: string) {
  const earlier = after ? runs.slice(0, runs.indexOf(after)) : [];
  const key = JSON.stringify([projectId, after, earlier, version]);
  const [found, setFound] = useState<{ key: string; run: string | null }>();
  useEffect(() => {
    if (!projectId || !after || earlier.length < 2) return;
    const { signal, abort } = withAbort();
    const revision = async (run: string) => {
      const deck = await api.getProjectArtifact(projectId, `simulation/runs/${run}/deck_provenance.json`, signal).catch(() => null);
      return (deck?.parsed_json as { geometry_revision?: number } | null | undefined)?.geometry_revision ?? null;
    };
    void (async () => {
      const solved = await revision(after);
      let run: string | null = null;
      for (const candidate of solved === null ? [] : [...earlier].reverse()) {
        const other = await revision(candidate);
        if (signal.aborted) return;
        if (other !== null && other !== solved) { run = candidate; break; }
      }
      if (!signal.aborted) setFound({ key, run: run ?? earlier.at(-1)! });
    })();
    return abort;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- key holds every input
  }, [key]);
  if (earlier.length < 2) return earlier.at(-1) ?? runs.at(-2) ?? null;
  return found?.key === key ? found.run : undefined;
}

/** Two runs side by side. A value the package does not record stays null. */
export function useRunComparison(projectId: string | null, before: string | null, after: string | null, version: string) {
  const [state, setState] = useState<RunComparisonState>({ status: "idle" });

  useEffect(() => {
    if (!projectId || !before || !after || before === after) {
      setState({ status: "idle" });
      return;
    }
    const { signal, abort } = withAbort();
    setState({ status: "loading" });
    void (async () => {
      const comparison = await api.compareRuns(projectId, before, after, signal);
      if (comparison.status !== "ok") throw new Error(comparison.message ?? comparison.code ?? "The runs could not be compared.");
      const mesh = await api.getProjectArtifact(projectId, "simulation/mesh/mesh_metadata.json", signal).catch(() => null);
      const cost = async (runId: string, revision: number | null): Promise<RunCost> => {
        const run = await api.getProjectArtifact(projectId, `simulation/runs/${runId}/solver_run.json`, signal).catch(() => null);
        const record = run?.parsed_json as { duration_seconds?: number } | null | undefined;
        const meta = mesh?.parsed_json as { geometry_revision?: number; element_count?: number } | null | undefined;
        return {
          seconds: record?.duration_seconds ?? null,
          // Only the latest mesh is kept; it speaks for a run solved on the same geometry.
          elements: revision !== null && meta?.geometry_revision === revision ? meta?.element_count ?? null : null,
        };
      };
      let geometryError: string | null = null;
      const unread = (error: unknown) => {
        geometryError = error instanceof Error ? error.message : String(error);
        return null;
      };
      const [costBefore, costAfter, geometryBefore, geometryAfter] = await Promise.all([
        cost(before, comparison.baseline.geometry_revision),
        cost(after, comparison.current.geometry_revision),
        loadRunGeometry(projectId, comparison.baseline.geometry_revision, signal).catch(unread),
        loadRunGeometry(projectId, comparison.current.geometry_revision, signal).catch(unread),
      ]);
      // With equal revisions the mesh belongs to one of the two runs, and nothing says which.
      if (comparison.baseline.geometry_revision === comparison.current.geometry_revision) costBefore.elements = null;
      if (signal.aborted) return;
      setState({
        status: "ready",
        comparison,
        cost: { before: costBefore, after: costAfter },
        geometryError,
        geometry: { before: geometryBefore, after: geometryAfter },
      });
    })().catch((error: unknown) => {
      if (!signal.aborted) setState({ status: "error", message: error instanceof Error ? error.message : String(error) });
    });
    return abort;
  }, [projectId, before, after, version]);

  return state;
}

function withAbort() {
  const controller = new AbortController();
  return { signal: controller.signal, abort: () => controller.abort() };
}
