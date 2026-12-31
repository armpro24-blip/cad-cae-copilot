import { useEffect, useState } from "react";

import { api } from "../api";

type Metrics = { peak_mpa: number; peak_mm: number; volume_mm3: number; force_n: number[] };
export type ExternalStudy = Metrics & {
  source: "text-to-cad";
  previous: (Metrics & { project_id: string }) | null;
};

export const STUDY_PATH = "simulation/external_study.json";

function validMetrics(item: Metrics) {
  return item && [item.peak_mpa, item.peak_mm, item.volume_mm3].every(Number.isFinite)
    && Array.isArray(item.force_n) && item.force_n.length === 3 && item.force_n.every(Number.isFinite);
}

/** Undefined while reading, null if the linked study cannot be read. */
export function useExternalStudy(id: string | null, version: string) {
  const [result, setResult] = useState<{ id: string; version: string; study: ExternalStudy | null }>();
  useEffect(() => {
    setResult(undefined);
    if (!id) return;
    const controller = new AbortController();
    const publish = (study: ExternalStudy | null) => {
      if (!controller.signal.aborted) setResult({ id, version, study });
    };
    void api.getProjectArtifact(id, STUDY_PATH, controller.signal).then(({ exists, parsed_json }) => {
      const study = parsed_json as ExternalStudy | null;
      publish(exists && study?.source === "text-to-cad" && validMetrics(study) &&
        (study.previous === null || (validMetrics(study.previous) && typeof study.previous.project_id === "string"))
        ? study : null);
    }).catch(() => publish(null));
    return () => controller.abort();
  }, [id, version]);
  return result?.id === id && result.version === version ? result.study : undefined;
}
