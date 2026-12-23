import { useCallback, useEffect, useState } from "react";

import { api } from "../api";
import type { AgentActivityEvent } from "../appUtils";
import { applyFeedEvent, type FeedItem } from "./runFeed";

/** Tool calls on the selected project: recent history, then live events. */
export function useRunFeed(selectedId: string | null) {
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [readOnlyTools, setReadOnlyTools] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    api.listTools()
      .then((tools) => setReadOnlyTools(new Set(tools.filter((tool) => tool.read_only).map((tool) => tool.name))))
      .catch(() => undefined); // Without the flags every call is listed, none is hidden.
  }, []);

  useEffect(() => {
    setFeed([]);
    if (!selectedId) return;
    let cancelled = false;
    api.getRecentActivity(selectedId)
      .then(({ events = [] }) => {
        if (cancelled) return;
        // Live events may have arrived first; replay them on top of the history.
        setFeed((live) => {
          const history = events.reduce((items, event) => applyFeedEvent(items, event), [] as FeedItem[]);
          const known = new Map(history.map((item) => [item.id, item]));
          for (const item of live) known.set(item.id, { ...item, startedAt: item.startedAt ?? known.get(item.id)?.startedAt ?? null });
          return [...known.values()];
        });
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [selectedId]);

  const onFeedEvent = useCallback((event: AgentActivityEvent) => {
    if (event.project_id && event.project_id === selectedId) setFeed((items) => applyFeedEvent(items, event));
  }, [selectedId]);

  return { feed, readOnlyTools, onFeedEvent };
}
