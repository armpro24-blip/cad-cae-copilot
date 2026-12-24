import { X } from "lucide-react";

import { changeSentence } from "../../app/changeSentence";
import { useI18n } from "../../i18n";
import type { ChangeRecord } from "../../types";

type ChangeNoteProps = {
  change: ChangeRecord;
  missedEdits: boolean;
  expanded?: boolean;
  onToggle?(): void;
  onDismiss(): void;
};

/** One sentence about the change whose faces are marked in the view. */
export function ChangeNote({ change, missedEdits, onDismiss, expanded, onToggle }: ChangeNoteProps) {
  const { language } = useI18n();
  return (
    <div className={change.unexpected_parts?.length ? "viewer-change is-warn" : "viewer-change"} role="status">
      <span data-i18n-skip>{changeSentence(change, language, missedEdits)}</span>
      {onToggle && (
        <button type="button" className="wb-button" onClick={onToggle}>
          {language === "zh-CN" ? (expanded ? "仅直径" : "全部更改面") : (expanded ? "Diameters only" : "All changed faces")}
        </button>
      )}
      <button type="button" className="wb-icon-button" aria-label="Dismiss" title="Dismiss (Esc)" onClick={onDismiss}>
        <X aria-hidden />
      </button>
    </div>
  );
}
