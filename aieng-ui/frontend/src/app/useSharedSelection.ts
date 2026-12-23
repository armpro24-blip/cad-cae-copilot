import { useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api";
import type { PickedFace } from "../appTypes";
import type { SharedSelection, ViewAxes } from "../types";
import type { ModelRevision } from "./useEditDiff";
import { faceIdsOf } from "./useGeometryPointers";

const SETTLE_MS = 300;

type UseSharedSelectionArgs = {
  revision: ModelRevision | null;
  selection: PickedFace[];
  view: ViewAxes | null;
  /** The selection has been checked against this revision's faces. */
  ready: boolean;
};

/**
 * Keeps the agent's copy of the selection and view current, so "this hole" and "to the
 * left" mean what the user sees. Returns true once the present selection has been stored.
 */
export function useSharedSelection({ revision, selection, view, ready }: UseSharedSelectionArgs): boolean {
  const [stored, setStored] = useState<string | null>(null);
  const attempted = useRef<string | null>(null);
  const projectId = revision?.projectId ?? null;
  const content = useMemo<Omit<SharedSelection, "selected_at"> | null>(() => revision && {
    geometry_id: revision.geometryId,
    revision_id: revision.revisionId,
    view,
    items: selection.map((item) => ({
      pointer: item.pointer,
      kind: item.kind ?? (item.pointer.startsWith("@face:") ? "face" : item.surface_type),
      label: item.label,
      face_ids: faceIdsOf(item),
      detail: item.detail ?? item.brief ?? "",
    })),
  }, [revision, selection, view]);
  const key = content && JSON.stringify([projectId, content]);

  useEffect(() => {
    if (!ready || !projectId || !content || key === attempted.current) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      attempted.current = key;
      const put = (items: SharedSelection["items"]) =>
        api.putSelection(projectId, { ...content, items, selected_at: new Date().toISOString() }, controller.signal);
      put(content.items)
        .then(() => setStored(key))
        .catch(async () => {
          // The agent must not take "this" for an earlier selection. Without one it works from words alone.
          if (!controller.signal.aborted && content.items.length) await put([]).catch(() => undefined);
          if (attempted.current === key) attempted.current = null;
        });
    }, SETTLE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [ready, projectId, key]);

  return key !== null && stored === key;
}
