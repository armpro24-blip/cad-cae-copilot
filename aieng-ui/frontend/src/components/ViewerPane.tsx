import { useRef, type ReactNode } from "react";

import { ModelViewer } from "./ModelViewer";
import { WorkflowStepper } from "./WorkflowStepper";
import { ResultsHero } from "./ResultsHero";
import { FieldPicker } from "./FieldPicker";
import { LoadCasePicker } from "./LoadCasePicker";
import { FieldLegend } from "./FieldLegend";
import { colormapCssStops } from "./viewer/fieldColors";
import { canonicalResultField, formatFieldValue, resultFieldLabel } from "./viewer/resultFields";
import { isEmbedMode } from "../app/embed";
import { useElementBottomVar } from "../app/useElementBottomVar";
import type { BrepGraphSnapshot, CadGenerationProgress, PickedFace } from "../appTypes";
import type { CaeSetupOverlayResponse, DesignReview, FieldOverlayConfig, ProjectRecord, SolverFieldDescriptor } from "../types";
import type { ResultsHeroView } from "../app/resultsHero";

type LoadCaseOption = {
  id: string;
  name?: string | null;
  type?: string | null;
};

type ViewerPaneProps = {
  designReview?: DesignReview;
  runtimeReady: boolean;
  runtimeProvider: string;
  selectedProject: ProjectRecord | null;
  effectiveViewerFormat: string | null;
  activeFieldDescriptor: SolverFieldDescriptor | null;
  selectedCaeField: string;
  onSelectCaeField(name: string): void;
  selectedLoadCaseId: string | null;
  loadCases: LoadCaseOption[];
  onSelectLoadCase(id: string): void;
  caeSetupOverlay?: CaeSetupOverlayResponse | null;
  caeResultsAvailable: boolean;
  caeSetupComplete: boolean;
  setupPrompt?: string | null;
  resultsHero: ResultsHeroView | null;
  effectiveViewerUrl?: string | null;
  pickedFaces: PickedFace[];
  onAddPickedFace(face: PickedFace): void;
  onClearPickedFaces(): void;
  onCopyPointer(text: string): void;
  cadGenerationProgress: CadGenerationProgress | null;
  highlightedFaceIds: Set<string>;
  brepSnapshot: BrepGraphSnapshot | null;
  onClearHighlightedFaces(): void;
  fieldOverlayConfig?: FieldOverlayConfig | null;
  onFieldOverlayConfigChange?(config: FieldOverlayConfig | null): void;
  onboarding: ReactNode;
};

export function ViewerPane({
  designReview,
  runtimeReady,
  runtimeProvider,
  selectedProject,
  effectiveViewerFormat,
  activeFieldDescriptor,
  selectedCaeField,
  onSelectCaeField,
  selectedLoadCaseId,
  loadCases,
  onSelectLoadCase,
  caeSetupOverlay,
  caeResultsAvailable,
  caeSetupComplete,
  setupPrompt,
  resultsHero,
  effectiveViewerUrl,
  pickedFaces,
  onAddPickedFace,
  onClearPickedFaces,
  onCopyPointer,
  cadGenerationProgress,
  highlightedFaceIds,
  brepSnapshot,
  onClearHighlightedFaces,
  fieldOverlayConfig,
  onFieldOverlayConfigChange,
  onboarding,
}: ViewerPaneProps) {
  // Publish the (content-variable) header height so the absolutely-positioned
  // inspector rail can always clear it — the results hero wraps taller on
  // narrow viewports, which a fixed top offset can't track.
  const headerRef = useRef<HTMLDivElement>(null);
  useElementBottomVar(headerRef, "--viewer-header-bottom");

  const modelPreview = !isEmbedMode() && !designReview && !activeFieldDescriptor && Boolean(effectiveViewerUrl);

  return (
    <section className="viewer-pane">
      <div className="viewer-header" ref={headerRef}>
        <div className="viewer-heading">
          <h1>{designReview ? "Design review" : modelPreview ? "Model Preview" : "Workbench"}</h1>
          <div className="viewer-header-status" aria-label="Model status">
            <span>{modelPreview && effectiveViewerFormat
              ? `${effectiveViewerFormat.toUpperCase()} preview`
              : selectedProject?.name ?? "No project"}</span>
            {designReview ? null : runtimeReady ? (
              <span className="status-ready">{runtimeProvider} ready</span>
            ) : (
              <span>Waiting for model</span>
            )}
          </div>
        </div>
        {!designReview && <WorkflowStepper
          key={selectedProject?.id}
          hasProject={Boolean(selectedProject)}
          hasGeometry={Boolean(effectiveViewerUrl)}
          hasCaeSetup={caeSetupComplete}
          setupPrompt={setupPrompt}
          hasResults={caeResultsAvailable}
        />}
        {designReview ? (
          <SavedReview
            key={selectedProject?.id}
            review={designReview}
            field={activeFieldDescriptor}
            enabled={Boolean(selectedCaeField)}
            onSelect={onSelectCaeField}
          />
        ) : <ResultsHero hero={resultsHero} />}
      </div>

      <div className="viewer-stage-shell">
        {!modelPreview && !onboarding && (
          <div className="viewer-stage-head">
            <div>
              <strong>Model Preview</strong>
              <span>{effectiveViewerFormat ? `${effectiveViewerFormat.toUpperCase()} preview` : "Import a model to preview it here"}</span>
            </div>
            <div className="viewer-stage-badge">
              {activeFieldDescriptor
                ? `${resultFieldLabel(activeFieldDescriptor.field_name)} field`
                : !effectiveViewerUrl ? "Waiting" : designReview ? "Geometry only" : "Ready"}
            </div>
          </div>
        )}
        <div className="viewer-canvas-shell" style={{ position: "relative" }}>
          {!designReview && caeResultsAvailable ? (
            <FieldPicker value={selectedCaeField} onChange={onSelectCaeField} />
          ) : null}
          {!designReview && caeResultsAvailable && loadCases.length > 0 ? (
            <LoadCasePicker
              value={selectedLoadCaseId}
              loadCases={loadCases}
              onChange={onSelectLoadCase}
            />
          ) : null}
          {!designReview && <FieldLegend
            descriptor={activeFieldDescriptor}
            config={fieldOverlayConfig}
            onChange={onFieldOverlayConfigChange}
          />}
          <ModelViewer
            savedReview={Boolean(designReview)}
            assetUrl={effectiveViewerUrl}
            assetFormat={effectiveViewerFormat}
            fieldDescriptor={activeFieldDescriptor}
            fieldOverlayConfig={fieldOverlayConfig}
            caeSetupOverlay={designReview?.status === "incomplete" ? null : caeSetupOverlay}
            projectId={selectedProject?.id ?? null}
            pickedFaces={pickedFaces}
            onAddPickedFace={onAddPickedFace}
            onClearPickedFaces={onClearPickedFaces}
            onCopyPointer={onCopyPointer}
            cadGenerationProgress={cadGenerationProgress}
            highlightedFaceIds={highlightedFaceIds}
            brepSnapshot={brepSnapshot}
            onClearHighlightedFaces={onClearHighlightedFaces}
          />
          {onboarding}
        </div>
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
