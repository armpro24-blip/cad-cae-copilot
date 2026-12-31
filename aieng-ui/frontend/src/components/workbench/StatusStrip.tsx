import { useEffect, useMemo, useRef, useState } from "react";

import type { ExternalStudy } from "../../app/useExternalStudy";
import type { LiveSyncStatus } from "../../appUtils";
import { formatFieldValue } from "../viewer/resultFields";
import { resolveVerdicts, staleResult, type Verdict } from "../../app/verdicts";
import type { ProjectSummary } from "../../types";

type StatusStripProps = {
  summary: ProjectSummary | null;
  loadCase: string | null;
  linked?: boolean;
  externalStudy?: ExternalStudy | null;
  missingExternalField?: boolean;
  live: LiveSyncStatus | string;
};

const LIVE: Record<string, [string, string]> = {
  live: ["Live", "ok"],
  connecting: ["Connecting", "idle"],
  reconnecting: ["Reconnecting", "warn"],
  polling: ["Polling", "warn"],
  offline: ["Not connected. Ask your agent to open the workbench.", "failed"],
};

/** Load case (when there is a choice), headline numbers, and the three separate verdicts. */
export function StatusStrip({ summary, loadCase, live, linked, externalStudy, missingExternalField }: StatusStripProps) {
  const [open, setOpen] = useState<Verdict["key"] | null>(null);
  const rootRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !rootRef.current?.contains(event.target as Node)) setOpen(null);
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  const message = !summary ? "Loading results…"
    : summary.summary_mode === "project_fallback" || summary.summary_mode === "error_fallback"
      ? "Results unavailable" : null;
  const result = summary?.cae?.result_summary;
  const provenance = linked && (externalStudy === undefined ? "Loading external study…"
    : !externalStudy ? "External study unavailable"
    : staleResult(result)?.warning ?? (missingExternalField ? "External VTU field unavailable" : "External VTU · Text-to-CAD"));
  const verdicts = useMemo(() => message || linked ? [] : resolveVerdicts(result), [message, linked, result]);
  // Before the first solve all three questions have the same answer.
  const nothingYet = verdicts.length > 0 && verdicts.every((verdict) => verdict.tone === "idle");
  const stress = message ? null : externalStudy ? { value: externalStudy.peak_mpa, unit: "MPa" } : linked ? null : result?.computed_values?.max_von_mises_stress;
  const displacement = message ? null : externalStudy ? { value: externalStudy.peak_mm, unit: "mm" } : linked ? null : result?.computed_values?.max_displacement;
  const [liveLabel, liveTone] = LIVE[live] ?? LIVE.connecting;

  return (
    <footer className="wb-status" ref={rootRef}>
      <div className="wb-verdicts">
        {(message || provenance) && <span role="status">{message || provenance}</span>}
        {nothingYet ? <span>Not solved yet</span> : verdicts.map((verdict) => (
          <div key={verdict.key} className="wb-verdict">
            <button
              type="button"
              className={`is-${verdict.tone}`}
              aria-expanded={open === verdict.key}
              onClick={() => setOpen(open === verdict.key ? null : verdict.key)}
            >
              <span>{verdict.question}</span>
              <strong>{verdict.value}</strong>
            </button>
            {open === verdict.key && (
              <div className="wb-popover wb-verdict-detail" role="dialog" aria-label={verdict.question}>
                {verdict.detail.map((line) => <p key={line}>{line}</p>)}
                {!verdict.detail.length && <p>Nothing recorded in this project.</p>}
              </div>
            )}
          </div>
        ))}
      </div>
      <div className="wb-status-facts">
        {(stress || displacement) && staleResult(result) && <strong>Historical results</strong>}
        {stress && <span title={linked ? "Peak VTU point von Mises stress" : "Peak of nodal-averaged stress"}>Peak stress <b>{formatFieldValue(stress.value, stress.unit)}</b></span>}
        {displacement && <span>Max displacement <b>{formatFieldValue(displacement.value, displacement.unit)}</b></span>}
        {!message && loadCase && <span className="wb-status-minor">Load case <b data-i18n-skip>{loadCase}</b></span>}
        {/* A working connection needs no words. */}
        <span title={liveLabel} role="status" aria-label={liveLabel}>
          <i className={`wb-dot is-${liveTone}`} aria-hidden />{live !== "live" && <> <span>{liveLabel}</span></>}
        </span>
      </div>
    </footer>
  );
}
