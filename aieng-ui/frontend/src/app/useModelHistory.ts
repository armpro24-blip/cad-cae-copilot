import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api";
import type { Notice } from "../appTypes";
import { useBrowserStorageState } from "./useBrowserStorageState";
import { humanizeApiError } from "./apiError";
import type { ModelRevision } from "./useEditDiff";

type UseModelHistoryArgs = {
  revision: ModelRevision | null;
  setNotice(notice: Notice | null): void;
  refresh(projectId: string): Promise<void>;
};

const REFUSALS: Array<[string, string]> = [
  ["revision_changed", "The model changed in the meantime. Check it, then try again."],
  ["cannot_save_current", "The current model could not be saved first, so it was left as it is."],
];

/** Show the current edit until dismissed, including when reopening a project. */
export function useModelHistory({ revision, setNotice, refresh }: UseModelHistoryArgs) {
  const seen = useRef<{ projectId: string; revisionId: string } | null>(null);
  const [missedEdits, setMissedEdits] = useState(false);
  const [dismissed, setDismissed] = useBrowserStorageState<Record<string, string>>(
    "aieng.dismissedChanges", {}, { storage: "local" },
  );
  const [stepping, setStepping] = useState(false);

  useEffect(() => {
    if (!revision) return;
    const last = seen.current;
    seen.current = revision;
    if (last?.projectId !== revision.projectId || last.revisionId !== revision.revisionId) {
      setMissedEdits(last?.projectId === revision.projectId && revision.change?.from_revision_id !== last.revisionId);
    }
  }, [revision]);

  const projectId = revision?.projectId;
  const identity = revision?.change ? `${revision.revisionId}:${revision.geometryId}` : null;
  const dismissChange = useCallback(() => {
    if (projectId && identity) setDismissed(previous => ({ ...previous, [projectId]: identity }));
  }, [projectId, identity, setDismissed]);
  // A first model has nothing to be compared with.
  const isFirstModel = revision?.change?.from_geometry_id === null && !revision.change.facts?.length;
  const shownChange = revision?.change && !isFirstModel && dismissed?.[revision.projectId] !== identity
    ? { change: revision.change, missedEdits } : null;

  async function step(redo: boolean) {
    if (!revision || stepping) return;
    setStepping(true);
    try {
      const result = await api.undo(revision.projectId, revision.revisionId, redo);
      if (result.code || result.status === "error") {
        const known = REFUSALS.some(([code]) => code === result.code);
        throw new Error((known ? result.code : result.message ?? result.code) ?? "");
      }
      await refresh(revision.projectId);
      if (result.unbound?.length) {
        setNotice({
          tone: "info",
          title: "Some loads or supports no longer fit this shape",
          detail: "Set them again before solving.",
        });
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setNotice({
        tone: "error",
        title: redo ? "Redo failed" : "Undo failed",
        detail: REFUSALS.find(([code]) => message.includes(code))?.[1] ?? humanizeApiError(message),
      });
      if (message.includes("revision_changed")) await refresh(revision.projectId).catch(() => undefined);
    } finally {
      setStepping(false);
    }
  }

  return { shownChange, dismissChange, step, stepping };
}
