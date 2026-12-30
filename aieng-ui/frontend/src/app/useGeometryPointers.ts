import { useCallback, useEffect, useMemo, useState, type Dispatch, type SetStateAction } from "react";

import { api } from "../api";
import type { BrepGraphSnapshot, Notice, PickedFace } from "../appTypes";
import { parseBrepGraphSnapshot } from "../appUtils";
import type { PointerToken } from "../components/PointerText";
import { faceItem } from "./modelTree";

type UseGeometryPointersArgs = {
  selectedId: string | null;
  modelKey: string;
  // Changes when the selected project's geometry is rebuilt; triggers a
  // B-Rep snapshot re-fetch (without clearing the current selection).
  geometryVersion?: string | null;
  setNotice: Dispatch<SetStateAction<Notice | null>>;
};

const faceIdOf = (item: PickedFace) =>
  item.pointer.startsWith("@face:") ? item.pointer.slice("@face:".length) : null;

export const faceIdsOf = (item: PickedFace): string[] =>
  item.faceIds ?? [faceIdOf(item)].filter((id): id is string => id !== null);

/** The one selection shared by the 3D view, the model browser and the agent task. */
export function useGeometryPointers({ selectedId, modelKey, geometryVersion = null, setNotice }: UseGeometryPointersArgs) {
  const [brepSnapshot, setBrepSnapshot] = useState<BrepGraphSnapshot | null>(null);
  const [checkedFor, setCheckedFor] = useState<{ version: string; geometryId: unknown; revisionId: unknown } | null>(null);
  const viewer = useMemo(() => Symbol(modelKey), [modelKey, checkedFor?.geometryId, checkedFor?.revisionId]);
  const [picks, setPicks] = useState({ viewer, modelKey, touched: false, selection: [] as PickedFace[] });
  const { selection } = picks;

  // Reset before rendering children; a recycled face ID is not a surviving pick.
  if (picks.viewer !== viewer) {
    setPicks({ viewer, modelKey, touched: false, selection: [] });
    if (picks.modelKey !== modelKey) {
      setBrepSnapshot(null);
      setCheckedFor(null);
    }
  }

  const setSelection = useCallback((update: (items: PickedFace[]) => PickedFace[], touched = true) => {
    // A pick-face request from the previous viewer can finish after replacement.
    setPicks(current => {
      if (current.viewer !== viewer) return current;
      const selection = update(current.selection);
      return selection === current.selection ? current : { ...current, selection, touched };
    });
  }, [viewer]);

  useEffect(() => {
    const controller = new AbortController();
    if (!selectedId) return;
    void (async () => {
      try {
        let raw: Record<string, unknown>;
        try {
          raw = await api.getBrepGraph(selectedId, controller.signal);
        } catch {
          raw = await api.buildBrepGraph(selectedId, controller.signal);
        }
        if (controller.signal.aborted) return;
        const next = parseBrepGraphSnapshot(raw);
        setBrepSnapshot(next);
        // A rebuild can retire faces; a selection must never name one that is gone.
        setPicks(current => {
          const kept = current.selection.filter(item => faceIdsOf(item).every(id => next.faces[id]));
          return kept.length === current.selection.length ? current : { ...current, selection: kept, touched: false };
        });
        setCheckedFor({ version: `${selectedId}:${geometryVersion}`, geometryId: raw.geometry_id, revisionId: raw.revision_id });
      } catch {
        if (!controller.signal.aborted) setBrepSnapshot(null);
      }
    })();
    return () => {
      controller.abort();
    };
    // geometryVersion re-fetches the graph after an in-place geometry rebuild
    // (e.g. agent cad.execute_build123d) so highlight + pick track new faces.
  }, [selectedId, geometryVersion, modelKey]);

  /** Replace the selection, or with `additive` add/remove one object. */
  const select = useCallback((picked: PickedFace, additive = false) => {
    const face = !picked.kind && brepSnapshot?.faces[faceIdOf(picked) ?? ""];
    const item = face ? faceItem(face) : picked;
    setSelection((items) => {
      if (!additive) return [item];
      const rest = items.filter((existing) => existing.pointer !== item.pointer);
      return rest.length < items.length ? rest : [...items, item];
    });
  }, [brepSnapshot, setSelection]);

  const clearSelection = useCallback(() => setSelection(() => []), [setSelection]);
  const restoreSelection = useCallback((expected: PickedFace[], saved: PickedFace[]) => {
    setSelection(items => items === expected ? saved : items, false);
  }, [setSelection]);

  const highlightedFaceIds = useMemo(
    () => new Set(selection.flatMap(faceIdsOf)),
    [selection],
  );

  const handlePointerClick = useCallback((token: PointerToken) => {
    const pointer = `@${token.kind}:${token.id}`;
    if (token.kind === "face") {
      select({ pointer, label: token.id, surface_type: "unknown", roles: [] });
      return;
    }
    if (token.kind === "feature" || token.kind === "group") {
      const group = brepSnapshot?.groups[token.id];
      const faceIds = (token.kind === "feature" ? brepSnapshot?.featureFaces[token.id] : undefined) ?? group?.members ?? [];
      if (faceIds.length) {
        select({ pointer, label: group?.label ?? token.id, surface_type: token.kind, roles: [], faceIds });
      } else {
        setNotice({ tone: "info", title: "Nothing to highlight", detail: `The model lists no faces for ${pointer}.` });
      }
      return;
    }
    if (token.kind === "artifact") {
      void navigator.clipboard?.writeText(token.id).catch(() => undefined);
      setNotice({ tone: "info", title: "Artifact path copied", detail: token.id });
      return;
    }
    setNotice({ tone: "info", title: pointer, detail: "This kind of reference has no location in the 3D view." });
  }, [brepSnapshot, select, setNotice]);

  const pointerContextValue = useMemo(
    () => ({ highlightedFaceIds, onClickPointer: handlePointerClick }),
    [highlightedFaceIds, handlePointerClick],
  );

  return {
    selection, select, clearSelection, highlightedFaceIds, brepSnapshot, pointerContextValue,
    selectionTouched: picks.touched,
    restoreSelection,
    /** False while the faces of a new geometry are still being read. */
    checkedModel: checkedFor?.version === `${selectedId}:${geometryVersion}` ? checkedFor : null,
  };
}
