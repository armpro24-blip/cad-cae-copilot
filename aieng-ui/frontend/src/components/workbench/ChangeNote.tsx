import { X } from "lucide-react";

import { changeSentence } from "../../app/changeSentence";
import { useI18n } from "../../i18n";
import type { ChangeRecord } from "../../types";

type ChangeNoteProps = {
  change: ChangeRecord;
  missedEdits: boolean;
  onDismiss(): void;
};

/** One sentence about the change whose faces are marked in the view. */
export function ChangeNote({ change, missedEdits, onDismiss }: ChangeNoteProps) {
  const { language } = useI18n();
  return (
    <div className={change.unexpected_parts?.length ? "viewer-change is-warn" : "viewer-change"} role="status">
      <span data-i18n-skip>{changeSentence(change, language, missedEdits)}</span>
      <button type="button" className="wb-icon-button" aria-label="Dismiss" title="Dismiss (Esc)" onClick={onDismiss}>
        <X aria-hidden />
      </button>
    </div>
  );
}
