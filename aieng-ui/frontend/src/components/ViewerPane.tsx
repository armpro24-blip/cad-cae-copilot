import type { ReactNode } from "react";

import { ModelViewer } from "./ModelViewer";
import { FieldPicker } from "./FieldPicker";
import { LoadCasePicker } from "./LoadCasePicker";
import { FieldLegend } from "./FieldLegend";
import { colormapCssStops } from "./viewer/fieldColors";
import { canonicalResultField, formatFieldValue } from "./viewer/resultFields";
import type { BrepGraphSnapshot, CadGenerationProgress, PickedFace } from "../appTypes";
import type {
  CaeSetupOverlayResponse, DesignReview, FieldOverlayConfig, FieldRegionsDocument, MeshDiagnosticsResponse,
  ProjectRecord, SolverFieldDescriptor, ViewAxes,
} from "../types";

type LoadCaseOption = {
  id: string;
  name?: string | null;
  type?: string | null;
};

type ViewerPaneProps = {
  linked?: boolean;
  designReview?: DesignReview;
  selectedProject: ProjectRecord | null;
  effectiveViewerFormat: string | null;
  showSavedModel: boolean;
  dataVersion: string;
  activeFieldDescriptor: SolverFieldDescriptor | null;
  selectedCaeField: string;
  onSelectCaeField(name: string): void;
  selectedLoadCaseId: string | null;
  loadCases: LoadCaseOption[];
  onSelectLoadCase(id: string): void;
  caeSetupOverlay?: CaeSetupOverlayResponse | null;
  caeResultsAvailable: boolean;
  resultWarning?: string;
  onSolveAgain?(): void;
  fieldRegions: FieldRegionsDocument | null;
  meshDiagnostics: MeshDiagnosticsResponse | null;
  compareGlb: ArrayBuffer | null;
  effectiveViewerUrl?: string | null;
  selection: PickedFace[];
  onSelect(item: PickedFace, additive: boolean): void;
  onClearSelection(): void;
  cadGenerationProgress: CadGenerationProgress | null;
  highlightedFaceIds: Set<string>;
  changedFaceIds?: string[];
  changeNote?: ReactNode;
  onViewChange?(view: ViewAxes): void;
  brepSnapshot: BrepGraphSnapshot | null;
  fieldOverlayConfig?: FieldOverlayConfig | null;
  onFieldOverlayConfigChange?(config: FieldOverlayConfig | null): void;
  onboarding: ReactNode;
};

export function ViewerPane({
  linked,
  designReview,
  selectedProject,
  effectiveViewerFormat,
  showSavedModel,
  dataVersion,
  activeFieldDescriptor,
  selectedCaeField,
  onSelectCaeField,
  selectedLoadCaseId,
  loadCases,
  onSelectLoadCase,
  caeSetupOverlay,
  caeResultsAvailable,
  resultWarning,
  onSolveAgain,
  fieldRegions,
  meshDiagnostics,
  compareGlb,
  effectiveViewerUrl,
  selection,
  onSelect,
  onClearSelection,
  cadGenerationProgress,
  highlightedFaceIds,
  changedFaceIds,
  changeNote,
  onViewChange,
  brepSnapshot,
  fieldOverlayConfig,
  onFieldOverlayConfigChange,
  onboarding,
}: ViewerPaneProps) {
  const incomplete = designReview?.status === "incomplete";
  return (
    <section className="viewer-pane">
      {brepSnapshot?.topologyUnavailable && (
        <div className="viewer-header" role="status">
          STEP faces are unavailable. Enable CAD support, then reimport the original STEP file as a new project.
        </div>
      )}
      {designReview && (
        <div className="viewer-header">
          {!activeFieldDescriptor && effectiveViewerUrl && <span>Geometry only</span>}
          <SavedReview
            key={selectedProject?.id}
            review={designReview}
            field={activeFieldDescriptor}
            enabled={Boolean(selectedCaeField)}
            onSelect={onSelectCaeField}
          />
        </div>
      )}
      <div className="viewer-stage">
        {!designReview && caeResultsAvailable && (
          <div className="viewer-fields">
            <FieldPicker linked={linked} value={selectedCaeField} onChange={onSelectCaeField} />
            {loadCases.length > 1 && (
              <LoadCasePicker value={selectedLoadCaseId} loadCases={loadCases} onChange={onSelectLoadCase} />
            )}
          </div>
        )}
        {!designReview && (
          <FieldLegend
            descriptor={activeFieldDescriptor}
            config={fieldOverlayConfig}
            warning={resultWarning}
            onSolveAgain={onSolveAgain}
            onChange={onFieldOverlayConfigChange}
          />
        )}
        <ModelViewer
          assetUrl={effectiveViewerUrl}
          assetFormat={effectiveViewerFormat}
          showSavedModel={showSavedModel && !designReview}
          dataVersion={dataVersion}
          fieldDescriptor={activeFieldDescriptor}
          fieldOverlayConfig={fieldOverlayConfig}
          caeSetupOverlay={incomplete ? null : caeSetupOverlay}
          fieldRegions={designReview ? null : fieldRegions}
          meshDiagnostics={meshDiagnostics}
          compareGlb={compareGlb}
          projectId={selectedProject?.id ?? null}
          selection={selection}
          onSelect={onSelect}
          onClearSelection={onClearSelection}
          cadGenerationProgress={cadGenerationProgress}
          highlightedFaceIds={highlightedFaceIds}
          changedFaceIds={changedFaceIds}
          changeNote={changeNote}
          onViewChange={onViewChange}
          brepSnapshot={brepSnapshot}
        />
        {!brepSnapshot?.topologyUnavailable && onboarding}
      </div>
    </section>
  );
}

function SavedReview({ review, field, enabled, onSelect }: {
  review: DesignReview;
  field: SolverFieldDescriptor | null;
  enabled: boolean;
  onSelect(name: string): void;
}) {
  if (review.status === "incomplete") {
    return (
      <div className="saved-review" role="status">
        <strong>Incomplete design review</strong> · {review.reason}
      </div>
    );
  }
  return (
    <section className="saved-review" aria-label="Saved design review">
      <strong>{review.title}</strong> · {review.decision}
      <div className="review-scale">
        <label>
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => onSelect(event.target.checked ? canonicalResultField(review.field) : "")}
          /> Displacement magnitude
        </label>
        {field ? (
          <span className="field-legend" aria-label="Displacement scale">
            {formatFieldValue(field.min_value)}
            <span style={{ background: `linear-gradient(to right, ${colormapCssStops(field.colormap, 64).join(",")})` }} />
            {formatFieldValue(field.max_value, "mm")}
          </span>
        ) : enabled ? "Loading field…" : `Peak ${formatFieldValue(review.peak_mm, "mm")}`}
      </div>
      <details>
        <summary>Review details and limitations · {review.run_id}</summary>
        <ul>{review.details.map((item, index) => <li key={index}>{item}</li>)}</ul>
        <strong>Limitations</strong>
        <ul>{review.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul>
      </details>
    </section>
  );
}
