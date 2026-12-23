import { X } from "lucide-react";

import type { CadGenerationProgress, ViewerLoadState } from "../../appTypes";
import type { FieldProbe } from "../../types";
import { CadProgressPanel } from "../CadProgressPanel";
import { formatFieldValue } from "./resultFields";

export type ViewerOverlaysProps = {
  viewerState: { status: ViewerLoadState; detail: string };
  fieldProbe: FieldProbe | null;
  onClearFieldProbe(): void;
  cadGenerationProgress: CadGenerationProgress | null;
};

/** Load state, the field value under the last click, and a running CAD build. */
export function ViewerOverlays({ viewerState, fieldProbe, onClearFieldProbe, cadGenerationProgress }: ViewerOverlaysProps) {
  return (
    <>
      {viewerState.status !== "ready" && viewerState.status !== "idle" && (
        <div className={`viewer-overlay state-${viewerState.status}`} role={viewerState.status === "error" ? "alert" : "status"}>
          <strong>{viewerState.status === "error" ? "The model could not be shown" : "Loading model"}</strong>
          {viewerState.status === "error" && <span>{viewerState.detail}</span>}
        </div>
      )}
      {fieldProbe && (
        <div className="viewer-field-probe" style={{ left: fieldProbe.screenX + 12, top: fieldProbe.screenY + 12 }}>
          <strong>{formatFieldValue(fieldProbe.value, fieldProbe.unit)}</strong>
          <button type="button" className="wb-icon-button" onClick={onClearFieldProbe} aria-label="Clear probe"><X aria-hidden /></button>
          <small>node ({fieldProbe.coord.map((value) => value.toFixed(1)).join(", ")}) mm</small>
        </div>
      )}
      {cadGenerationProgress && (
        <div className="viewer-cad-progress-overlay">
          <CadProgressPanel progress={cadGenerationProgress} />
        </div>
      )}
    </>
  );
}
