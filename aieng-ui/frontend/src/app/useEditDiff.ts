import { useEffect, useState } from "react";

import { api } from "../api";
import type { ChangeRecord, EditDiffResponse } from "../types";

type UseEditDiffArgs = {
  selectedId: string | null;
  /** Re-fetch when the project's geometry is rebuilt (same trigger as the preview asset). */
  geometryVersion?: string | null;
};

/** Identity of the open model. Null when the backend does not report revisions. */
export type ModelRevision = {
  projectId: string;
  /** The geometryVersion this was read for. */
  version: string | null;
  geometryId: string | null;
  revisionId: string;
  /** Undefined when the backend has no undo. */
  canUndo?: boolean;
  canRedo?: boolean;
  /** The change that led to this revision, when it was recorded. */
  change: ChangeRecord | null;
};

function modelRevision(data: EditDiffResponse, projectId: string, version: string | null): ModelRevision | null {
  if (!data.revision_id) return null;
  return {
    projectId,
    version,
    geometryId: data.geometry_id ?? null,
    revisionId: data.revision_id,
    canUndo: data.can_undo,
    canRedo: data.can_redo,
    change: data.available && data.to_revision_id === data.revision_id &&
      (!("to_geometry_id" in data) || data.to_geometry_id === data.geometry_id) ? data : null,
  };
}

/**
 * The most recent edit's record (#226) and the revision of the model it belongs to.
 * `editDiff` is null for projects without an edit or a package.
 */
export function useEditDiff({ selectedId, geometryVersion = null }: UseEditDiffArgs) {
  const [editDiff, setEditDiff] = useState<EditDiffResponse | null>(null);
  const [revision, setRevision] = useState<ModelRevision | null>(null);

  useEffect(() => {
    setEditDiff(null);
    setRevision(null);
  }, [selectedId]);

  useEffect(() => {
    const controller = new AbortController();
    if (!selectedId) return;
    void (async () => {
      try {
        const data = await api.getEditDiff(selectedId, controller.signal);
        if (controller.signal.aborted) return;
        setEditDiff(data && data.available ? data : null);
        setRevision(data ? modelRevision(data, selectedId, geometryVersion) : null);
      } catch {
        if (controller.signal.aborted) return;
        setEditDiff(null);
        setRevision(null);
      }
    })();
    return () => {
      controller.abort();
    };
  }, [selectedId, geometryVersion]);

  return { editDiff, revision };
}
