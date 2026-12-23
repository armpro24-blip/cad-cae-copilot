import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api";
import type { Notice } from "../appTypes";
import type { ChangeRecord } from "../types";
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

/** Shows each change made while the project is open, and steps back and forth through them. */
export function useModelHistory({ revision, setNotice, refresh }: UseModelHistoryArgs) {
  const seen = useRef<{ projectId: string; revisionId: string } | null>(null);
  const [shown, setShown] = useState<{ change: ChangeRecord; missedEdits: boolean } | null>(null);
  const [stepping, setStepping] = useState(false);

  useEffect(() => {
    if (!revision) return;
    const last = seen.current;
    seen.current = revision;
    if (last?.projectId !== revision.projectId) {
      setShown(null); // Opening a project is not a change.
    } else if (last.revisionId !== revision.revisionId) {
      setShown(revision.change && {
        change: revision.change,
        missedEdits: revision.change.from_revision_id !== last.revisionId,
      });
    }
  }, [revision]);

  const dismissChange = useCallback(() => setShown(null), []);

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

  return { shownChange: shown?.change.to_revision_id === revision?.revisionId ? shown : null, dismissChange, step, stepping };
}
