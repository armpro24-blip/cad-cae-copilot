import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import type { BrepGraphSnapshot, PickedFace } from "../appTypes";
import type { ViewAxes } from "../types";
import { faceItem, partNodes } from "./modelTree";
import type { ModelRevision } from "./useEditDiff";
import { faceIdsOf } from "./useGeometryPointers";

type UseSharedSelectionArgs = {
  revision: ModelRevision | null;
  selection: PickedFace[];
  view: ViewAxes | null;
  ready: boolean;
  touched: boolean;
  selectionVersion: number;
  brepSnapshot: BrepGraphSnapshot | null;
  restoreSelection(expected: PickedFace[], saved: PickedFace[]): void;
};

const kindOf = (item: PickedFace) => item.kind ?? (item.pointer.startsWith("@face:") ? "face" : item.surface_type);

/** Only explicit picks and clears write. Every confirmation comes from a current server read. */
export function useSharedSelection({
  revision, selection, view, ready, touched, selectionVersion, brepSnapshot, restoreSelection,
}: UseSharedSelectionArgs): boolean {
  const [refresh, setRefresh] = useState(0);
  const [confirmed, setConfirmed] = useState<PickedFace[] | null>(null);
  const pending = useRef<Promise<unknown> | null>(null);

  useEffect(() => {
    const recheck = () => {
      setConfirmed(null);
      setRefresh(value => value + 1);
    };
    window.addEventListener("focus", recheck);
    document.addEventListener("visibilitychange", recheck);
    return () => {
      window.removeEventListener("focus", recheck);
      document.removeEventListener("visibilitychange", recheck);
    };
  }, []);

  useEffect(() => {
    if (!ready || !revision || !touched) return;
    const controller = new AbortController();
    pending.current = api.putSelection(revision.projectId, {
      geometry_id: revision.geometryId,
      revision_id: revision.revisionId,
      selected_at: new Date().toISOString(),
      view,
      items: selection.map(item => ({
        pointer: item.pointer, kind: kindOf(item), face_ids: faceIdsOf(item),
        label: item.label, detail: item.detail ?? item.brief ?? "",
      })),
    }, controller.signal).catch(() => {
      // A newer selection may have won. Read it back; never retry as a clear.
    });
    return () => {
      controller.abort();
      pending.current = null;
    };
    // Capture view and revision at the action, never re-publish when either changes.
  }, [selection]);

  useEffect(() => {
    setConfirmed(null);
    if (!ready || !revision) return;
    const controller = new AbortController();
    const { signal } = controller;
    void (async () => {
      await pending.current;
      if (signal.aborted) return;
      const snapshot = await api.getSelection(revision.projectId, signal);
      if (signal.aborted || snapshot.geometry_id !== revision.geometryId ||
          snapshot.revision_id !== revision.revisionId) return;
      const items = snapshot.selection_state === "current" ? snapshot.selection?.items : [];
      if (!items || items.some(item => item.face_ids.some(id => !brepSnapshot?.faces[id]))) return;
      if (items.length === selection.length && items.every((item, index) => {
        const local = selection[index];
        return item.pointer === local.pointer && item.kind === kindOf(local)
          && JSON.stringify(item.face_ids) === JSON.stringify(faceIdsOf(local));
      })) {
        if (snapshot.selection_state !== "stale") setConfirmed(selection);
        return;
      }
      restoreSelection(selection, items.map(({ pointer, kind, face_ids }) => {
        if (kind === "face") return faceItem(brepSnapshot!.faces[face_ids[0]]);
        const part = kind === "part" && partNodes(brepSnapshot).find(node => node.item.pointer === pointer);
        if (part) return part.item;
        return {
          pointer, label: brepSnapshot?.groups[pointer.replace(/^@\w+:/, "")]?.label ?? pointer, surface_type: kind, roles: [], faceIds: face_ids,
          kind: kind === "feature" || kind === "group" ? undefined : kind,
        };
      }));
    })().catch(() => { /* Keep the local selection visibly unconfirmed. */ });
    return () => controller.abort();
  }, [ready, revision, selection, selectionVersion, refresh, brepSnapshot, restoreSelection]);

  return ready && confirmed === selection;
}
