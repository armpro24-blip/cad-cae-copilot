import { useEffect, useState } from "react";

import { toolTitle, type FeedItem } from "../../app/runFeed";

type RunFeedProps = { items: FeedItem[]; readOnlyTools: Set<string> };

const clock = (seconds: number | null) =>
  seconds === null ? "" : new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

const duration = (seconds: number) =>
  seconds < 10 ? `${seconds.toFixed(1)} s` : seconds < 60 ? `${Math.round(seconds)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;

/** What the agent did, newest first. Look-ups are counted, not listed, until asked for. */
export function RunFeed({ items, readOnlyTools }: RunFeedProps) {
  const [showReads, setShowReads] = useState(false);
  const running = items.some((item) => item.status === "running");
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [running]);

  const isRead = (item: FeedItem) => readOnlyTools.has(item.tool) && (item.status === "ok" || item.status === "running");
  const reads = items.filter(isRead).length;
  const shown = items.filter((item) => showReads || !isRead(item)).reverse();

  // An error or question stays open until a later call of the same tool supersedes it.
  const isOpen = (item: FeedItem) => (item.status === "failed" || item.status === "question")
    && items.filter((other) => other.tool === item.tool).at(-1) === item;

  return (
    <section className="wb-section" aria-label="Agent activity">
      <h3>
        <span>Activity</span>
        {reads > 0 && (
          <button type="button" className="wb-link" aria-pressed={showReads} onClick={() => setShowReads(!showReads)}>
            {showReads ? "Hide look-ups" : `Show ${reads} look-ups`}
          </button>
        )}
      </h3>
      {!shown.length && <p className="wb-empty">Nothing has run on this project since the backend started.</p>}
      <ol className="wb-feed" aria-live="polite">
        {shown.map((item) => (
          <li key={item.id} className={`is-${item.status}`}>
            <details open={isOpen(item) || undefined}>
              <summary>
                <i className={`wb-dot is-${item.status}`} aria-hidden />
                <span className="wb-ellipsis">{toolTitle(item.tool)}{item.status === "question" && " needs an answer"}</span>
                <span className="wb-num">
                  {item.status === "running" && item.startedAt !== null
                    ? duration(Math.max(0, now - item.startedAt))
                    : item.startedAt !== null && item.endedAt !== null
                      ? duration(Math.max(0, item.endedAt - item.startedAt))
                      : clock(item.endedAt)}
                </span>
              </summary>
              <div className="wb-feed-detail" data-i18n-skip>
                {item.message && <p>{item.message}</p>}
                {item.remediation && <p>{item.remediation}</p>}
                {item.codePreview && <pre>{item.codePreview}</pre>}
                <small>{[item.tool, item.code, clock(item.startedAt ?? item.endedAt)].filter(Boolean).join(" · ")}</small>
              </div>
            </details>
          </li>
        ))}
      </ol>
    </section>
  );
}
