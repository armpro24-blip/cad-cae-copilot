import { useEffect } from "react";
import { Redo2, Undo2 } from "lucide-react";

type UndoRedoProps = {
  canUndo: boolean;
  canRedo: boolean;
  onStep(redo: boolean): void;
};

/** Steps the model back and forth, by button or by the usual keys. */
export function UndoRedo({ canUndo, canRedo, onStep }: UndoRedoProps) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.repeat) return;
      if (target?.closest?.("input, textarea, select, [contenteditable], [role=dialog]")) return;
      const key = event.key.toLowerCase();
      if (key !== "z" && key !== "y") return;
      const redo = key === "y" || event.shiftKey;
      event.preventDefault();
      if (redo ? canRedo : canUndo) onStep(redo);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <>
      <button type="button" className="wb-icon-button" aria-label="Undo" title="Undo (Ctrl+Z)" disabled={!canUndo} onClick={() => onStep(false)}>
        <Undo2 aria-hidden />
      </button>
      <button type="button" className="wb-icon-button" aria-label="Redo" title="Redo (Ctrl+Shift+Z)" disabled={!canRedo} onClick={() => onStep(true)}>
        <Redo2 aria-hidden />
      </button>
    </>
  );
}
