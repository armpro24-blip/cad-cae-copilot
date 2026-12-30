import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import * as THREE from "three";

import { assemblyAlertCounts } from "../app/geometryReport";
import { hotspotItems } from "../app/modelTree";
import { meshDiagnosticsSummary } from "../app/meshDiagnostics";
import { useGeometryReport } from "../app/useGeometryReport";
import { useMeshPreview } from "../app/useMeshPreview";
import type { BrepGraphSnapshot, CadGenerationProgress, PickedFace } from "../appTypes";
import type { ViewerState } from "./viewer/hooks/useAssetLoader";
import { resolveAssetFormat } from "../appUtils";
import type { CaeSetupOverlayResponse, FieldOverlayConfig, FieldProbe, FieldRegionCluster, FieldRegionsDocument, MeshDiagnosticsResponse, SolverFieldDescriptor, ViewAxes } from "../types";
import { fitCameraToObject } from "./viewer/camera";
import { modelToDisplayVec, viewAxes } from "./viewer/coordinateFrames";
import { ViewerOverlays } from "./viewer/ViewerOverlays";
import { ViewerToolbar, type ViewerToggle, type ViewName } from "./viewer/ViewerToolbar";
import { CHANGE_COLOR, SELECTION_COLOR } from "./viewer/highlights";
import { DeformationControls } from "./viewer/DeformationControls";
import { ClippingPlaneControls } from "./viewer/ClippingPlaneControls";
import { viewerIsBeyond, type ClipAxis } from "./viewer/clippingPlane";
import {
  useThreeScene,
  useAssetLoader,
  useFacePicker,
  useFaceIdentityMaps,
  useHighlightOverlay,
  useAssemblyCheckOverlay,
  useFieldMarkerOverlay,
  useFieldProbe,
  useFieldColorOverlay,
  useCaeSetupOverlay,
  useFieldRegionOverlay,
  useMeshPreviewOverlay,
  useDeformedShape,
  useDeformationOrchestration,
  useClippingPlane,
  useCompareOutline,
} from "./viewer/hooks";

// Viewing directions in the model frame (Z up, front faces −Y).
const VIEW_DIRECTIONS: Record<Exclude<ViewName, "iso">, [number, number, number]> = {
  front: [0, -1, 0], right: [1, 0, 0], top: [0, 0, 1],
};
const VIEW_KEYS: Record<string, ViewName> = { "1": "iso", "2": "front", "3": "right", "4": "top" };

export function ModelViewer({
  assetUrl,
  assetFormat,
  showSavedModel,
  dataVersion,
  fieldDescriptor,
  fieldOverlayConfig,
  caeSetupOverlay,
  fieldRegions,
  meshDiagnostics,
  compareGlb,
  projectId,
  selection,
  onSelect,
  onClearSelection,
  cadGenerationProgress,
  highlightedFaceIds,
  changedFaceIds,
  changeNote,
  onViewChange,
  brepSnapshot,
}: {
  assetUrl?: string | null;
  assetFormat?: string | null;
  showSavedModel?: boolean;
  /** Changes when the package's mesh or results may have changed. */
  dataVersion?: string | null;
  fieldDescriptor?: SolverFieldDescriptor | null;
  fieldOverlayConfig?: FieldOverlayConfig | null;
  caeSetupOverlay?: CaeSetupOverlayResponse | null;
  fieldRegions?: FieldRegionsDocument | null;
  meshDiagnostics?: MeshDiagnosticsResponse | null;
  /** Earlier geometry to outline over the current one. */
  compareGlb?: ArrayBuffer | null;
  projectId?: string | null;
  selection: PickedFace[];
  onSelect(item: PickedFace, additive: boolean): void;
  onClearSelection(): void;
  cadGenerationProgress: CadGenerationProgress | null;
  highlightedFaceIds: Set<string>;
  /** Faces of the change being shown; they take the place of the selection. */
  changedFaceIds?: string[];
  changeNote?: ReactNode;
  /** Called when the camera comes to rest, not while it moves. */
  onViewChange?(view: ViewAxes): void;
  brepSnapshot: BrepGraphSnapshot | null;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const objectRef = useRef<THREE.Object3D | null>(null);
  const [objectReadyKey, setObjectReadyKey] = useState(0);
  const [viewerState, setViewerState] = useState<ViewerState>({
    status: "idle",
    detail: "Waiting for preview asset",
  });
  const [webglMissing, setWebglMissing] = useState(false);
  const [showAssemblyCheck, setShowAssemblyCheck] = useState(false);
  const [markersChoice, setMarkersChoice] = useState<boolean | null>(null);
  const [fieldProbe, setFieldProbe] = useState<FieldProbe | null>(null);
  const [setupChoice, setSetupChoice] = useState<boolean | null>(null);
  // A result shows its colours and its highest value. Loads and supports appear with it only on
  // request: by their button, or by selecting one in the model browser.
  const showCaeSetup = setupChoice
    ?? (!fieldDescriptor || selection.some((item) => item.kind === "load" || item.kind === "support"));
  const [showAllRegions, setShowAllRegions] = useState(false);
  const selectedPointers = selection.map((item) => item.pointer).join("\n");
  const shownRegions = useMemo(() => {
    if (!fieldRegions || showAllRegions) return fieldRegions ?? null;
    const highest = Math.max(...fieldRegions.clusters.map((cluster) => cluster.magnitude.value));
    const selected = selectedPointers.split("\n");
    return { ...fieldRegions, clusters: fieldRegions.clusters.filter(
      (cluster) => cluster.magnitude.value === highest || selected.includes(cluster.id)) };
  }, [fieldRegions, showAllRegions, selectedPointers]);

  // Clear the probe readout when the active field or project changes.
  useEffect(() => {
    setFieldProbe(null);
  }, [fieldDescriptor?.project_id, fieldDescriptor?.field_name]);

  const caeSetupAvailable = Boolean(
    caeSetupOverlay &&
      ((caeSetupOverlay.loads && caeSetupOverlay.loads.length > 0) ||
        (caeSetupOverlay.constraints && caeSetupOverlay.constraints.length > 0)),
  );
  const [showMeshPreview, setShowMeshPreview] = useState(false);
  const [clipEnabled, setClipEnabled] = useState(false);
  const [clipAxis, setClipAxis] = useState<ClipAxis>("x");
  const [clipPosition, setClipPosition] = useState(0.5);
  const [clipFlip, setClipFlip] = useState(false);

  // Peak/min markers only make sense for a real solver field with per-node data.
  const fieldMarkersAvailable = Boolean(
    fieldDescriptor &&
      fieldDescriptor.source === "frd" &&
      Array.isArray(fieldDescriptor.values) &&
      fieldDescriptor.values.length > 0,
  );

  const { geometryReport } = useGeometryReport({
    selectedId: projectId ?? null,
    geometryVersion: assetUrl ?? null,
  });
  const { meshPreview } = useMeshPreview({
    selectedId: projectId ?? null,
    geometryVersion: dataVersion ?? assetUrl ?? null,
  });
  const assemblyAlerts = assemblyAlertCounts(geometryReport);
  const resolvedAssetFormat = resolveAssetFormat(assetUrl, assetFormat);
  const fieldRegionsAvailable = Boolean(fieldRegions && fieldRegions.clusters.length > 0);
  const meshPreviewAvailable = Boolean(meshPreview && meshPreview.element_count && meshPreview.element_count > 0);
  const meshDiagnosticSummary = meshDiagnosticsSummary(meshDiagnostics ?? null);

  // 1. Three.js scene lifecycle
  const {
    sceneRef,
    cameraRef,
    rendererRef,
    controlsRef,
    highlightGroupRef,
    assemblyGroupRef,
    markerGroupRef,
    caeSetupGroupRef,
    fieldRegionGroupRef,
    meshPreviewGroupRef,
    deformedGroupRef,
  } = useThreeScene(hostRef, () => setWebglMissing(true));

  // 2. Asset loading
  useAssetLoader(
    sceneRef,
    cameraRef,
    controlsRef,
    objectRef,
    assetUrl,
    assetFormat,
    () => setObjectReadyKey((k) => k + 1),
    setViewerState,
  );

  // 8. Paint the active field; the asset itself stays loaded.
  const misaligned = useFieldColorOverlay(objectRef, fieldDescriptor, fieldOverlayConfig, objectReadyKey);

  // 8b. Axis-aligned clipping plane for internal field inspection.
  useClippingPlane(
    rendererRef,
    sceneRef,
    objectRef,
    fieldDescriptor,
    fieldOverlayConfig,
    clipEnabled,
    clipAxis,
    clipPosition,
    clipFlip,
    objectReadyKey,
  );

  // 3. Face identity maps (viewer↔model transform + primitive↔face)
  const { displayTransformRef, primitiveFaceRef, faceMeshesRef } = useFaceIdentityMaps(
    objectRef,
    brepSnapshot,
    resolvedAssetFormat,
    objectReadyKey,
  );

  // 4. Face picking (raycast + backend fallback)
  useFacePicker(
    hostRef,
    objectRef,
    cameraRef,
    primitiveFaceRef,
    displayTransformRef,
    projectId,
    onSelect,
    onClearSelection,
  );

  // 5. Highlight overlay
  const markedFaceIds = useMemo(
    () => (changedFaceIds?.length ? new Set(changedFaceIds) : highlightedFaceIds),
    [changedFaceIds, highlightedFaceIds],
  );
  useHighlightOverlay(
    highlightGroupRef,
    faceMeshesRef,
    markedFaceIds,
    brepSnapshot,
    objectRef,
    displayTransformRef,
    objectReadyKey,
    changedFaceIds?.length ? CHANGE_COLOR : SELECTION_COLOR,
  );

  // 6. Assembly-check overlay
  useAssemblyCheckOverlay(
    assemblyGroupRef,
    showAssemblyCheck,
    geometryReport,
    displayTransformRef,
    objectReadyKey,
  );

  // Hot spots with a recorded peak already mark the maximum; show both only on request.
  const peaksMarked = fieldRegionsAvailable && fieldRegions!.clusters.every((cluster) => cluster.peak_location);
  const showFieldMarkers = markersChoice ?? !peaksMarked;

  // 7. Field peak/min markers
  useFieldMarkerOverlay(
    markerGroupRef,
    showFieldMarkers && fieldMarkersAvailable,
    fieldDescriptor,
    displayTransformRef,
    objectReadyKey,
  );

  // 9. Click-to-query field probe
  useFieldProbe(
    hostRef,
    objectRef,
    cameraRef,
    primitiveFaceRef,
    displayTransformRef,
    fieldDescriptor,
    setFieldProbe,
  );

  // 10. CAE setup overlay (loads, constraints, bound faces)
  useCaeSetupOverlay(
    caeSetupGroupRef,
    showCaeSetup && caeSetupAvailable,
    caeSetupOverlay ?? null,
    faceMeshesRef,
    objectRef,
    brepSnapshot,
    displayTransformRef,
    objectReadyKey,
  );

  // 11. FE mesh preview overlay
  useMeshPreviewOverlay(
    meshPreviewGroupRef,
    showMeshPreview && meshPreviewAvailable,
    meshPreview,
    displayTransformRef,
    objectReadyKey,
  );

  // 11b. Deformed-shape overlay state (availability, toggle, auto scale, animation).
  const {
    deformationAvailable,
    showDeformedShape,
    setShowDeformedShape,
    deformationScale,
    setDeformationScale,
    animationActive,
    setAnimationActive,
    animationMode,
    setAnimationMode,
  } = useDeformationOrchestration(fieldDescriptor, objectRef, objectReadyKey);

  // 11c. Displacement-warped deformed shape overlay
  useDeformedShape(
    objectRef,
    deformedGroupRef,
    fieldDescriptor,
    showDeformedShape,
    deformationScale,
    objectReadyKey,
    fieldOverlayConfig,
    animationActive,
    animationMode,
  );

  // 12. Field-region cluster markers
  useFieldRegionOverlay(
    fieldRegionGroupRef,
    fieldRegionsAvailable,
    shownRegions,
    objectRef,
    displayTransformRef,
    objectReadyKey,
  );

  useCompareOutline(sceneRef, compareGlb);

  // 13. A hot-spot marker sits on a face, so it is tested before face picking
  // (capture phase) and keeps the click to itself.
  useEffect(() => {
    const host = hostRef.current;
    const camera = cameraRef.current;
    const group = fieldRegionGroupRef.current;
    if (!host || !camera || !group || !fieldRegions) return;
    const raycaster = new THREE.Raycaster();
    const onClick = (event: MouseEvent) => {
      const rect = host.getBoundingClientRect();
      raycaster.setFromCamera(new THREE.Vector2(
        ((event.clientX - rect.left) / rect.width) * 2 - 1,
        -((event.clientY - rect.top) / rect.height) * 2 + 1,
      ), camera);
      let marker: THREE.Object3D | null = raycaster.intersectObjects(group.children, true)[0]?.object ?? null;
      while (marker && marker.userData?.type !== "field-region-cluster") marker = marker.parent;
      const cluster = marker?.userData.cluster as FieldRegionCluster | undefined;
      const item = hotspotItems(fieldRegions, brepSnapshot).find((spot) => spot.pointer === cluster?.id);
      if (!item) return;
      event.stopImmediatePropagation();
      onSelect(item, event.shiftKey || event.ctrlKey || event.metaKey);
    };
    host.addEventListener("click", onClick, true);
    return () => host.removeEventListener("click", onClick, true);
  }, [fieldRegions, brepSnapshot, onSelect, fieldRegionGroupRef, cameraRef]);

  // Centre on a hot spot when it is selected, here or in the model browser.
  const focus = selection.at(-1)?.point;
  useEffect(() => {
    const controls = controlsRef.current;
    const camera = cameraRef.current;
    if (!focus || !controls || !camera) return;
    const center = modelToDisplayVec(...focus, displayTransformRef.current);
    camera.position.add(center.clone().sub(controls.target));
    controls.target.copy(center);
    controls.update();
  }, [focus, controlsRef, cameraRef, displayTransformRef]);

  const look = useCallback((view?: ViewName) => {
    const controls = controlsRef.current;
    const camera = cameraRef.current;
    const object = objectRef.current;
    if (!controls || !camera || !object) return;
    const direction = !view
      ? camera.position.clone().sub(controls.target)
      : view === "iso" ? undefined : modelToDisplayVec(...VIEW_DIRECTIONS[view], displayTransformRef.current);
    fitCameraToObject(camera, controls, object, direction);
  }, [cameraRef, controlsRef, displayTransformRef]);

  // The side columns appear after the model does. Keep it framed until the user moves the camera.
  useEffect(() => {
    const host = hostRef.current;
    if (!host || !objectReadyKey) return;
    let moved = false;
    const onMove = () => { moved = true; };
    host.addEventListener("pointerdown", onMove);
    host.addEventListener("wheel", onMove, { passive: true });
    const observer = new ResizeObserver(() => { if (!moved) look(); });
    observer.observe(host);
    return () => {
      observer.disconnect();
      host.removeEventListener("pointerdown", onMove);
      host.removeEventListener("wheel", onMove);
    };
  }, [look, objectReadyKey]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.ctrlKey || event.metaKey || event.altKey || target?.closest?.("input, textarea, select, [contenteditable]")) return;
      if (event.key === "Escape") onClearSelection();
      else if (event.key.toLowerCase() === "f") look();
      else if (VIEW_KEYS[event.key]) look(VIEW_KEYS[event.key]);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [look, onClearSelection]);

  useEffect(() => {
    const controls = controlsRef.current;
    const camera = cameraRef.current;
    if (!controls || !camera || !objectReadyKey || !onViewChange) return;
    let timer = 0;
    const settle = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => onViewChange(viewAxes(camera, displayTransformRef.current)), 300);
    };
    settle();
    controls.addEventListener("change", settle);
    return () => {
      window.clearTimeout(timer);
      controls.removeEventListener("change", settle);
    };
  }, [onViewChange, objectReadyKey, controlsRef, cameraRef, displayTransformRef]);

  // Take away the half nearer the viewer, so that the cut can be seen at once.
  const cutAcross = (axis: ClipAxis) => {
    setClipAxis(axis);
    if (objectRef.current && cameraRef.current) {
      setClipFlip(viewerIsBeyond(objectRef.current, axis, cameraRef.current.position));
    }
  };
  const flip = (set: (update: (on: boolean) => boolean) => void) => () => set((on) => !on);
  const toggles = ([
    [caeSetupAvailable, "setup", showCaeSetup, () => setSetupChoice(!showCaeSetup)],
    [(fieldRegions?.clusters.length ?? 0) > 1, "regions", showAllRegions, flip(setShowAllRegions)],
    [fieldMarkersAvailable, "markers", showFieldMarkers, () => setMarkersChoice(!showFieldMarkers)],
    [meshPreviewAvailable, "mesh", showMeshPreview, flip(setShowMeshPreview)],
    [assemblyAlerts.total > 0, "assembly", showAssemblyCheck, flip(setShowAssemblyCheck)],
    [deformationAvailable, "deform", showDeformedShape, () => setShowDeformedShape(!showDeformedShape)],
    [objectReadyKey > 0, "section", clipEnabled, () => { cutAcross(clipAxis); setClipEnabled(!clipEnabled); }],
  ] as Array<[boolean, ViewerToggle["key"], boolean, () => void]>)
    .filter(([available]) => available)
    .map(([, key, on, onToggle]) => ({ key, on, onToggle }));

  return (
    <div className="viewer-canvas-shell">
      <div className="viewer-canvas" ref={hostRef} />
      {!webglMissing && assetUrl && (
        <ViewerToolbar toggles={toggles} onView={look} onFit={() => look()}>
          {showSavedModel && !compareGlb && !fieldDescriptor && viewerState.status === "ready" &&
            viewerState.assetUrl === assetUrl && viewerState.assetFormat === assetFormat && (
              <strong className="viewer-dock">3D view: saved model</strong>
            )}
          {changeNote}
          {showMeshPreview && meshPreview && (
            <div className="viewer-dock viewer-mesh-facts">
              <span>
                <b>{meshPreview.element_count?.toLocaleString("en-US")}</b> elements
                {meshPreview.target_size_mm != null && ` · ${meshPreview.target_size_mm} mm`}
              </span>
              {meshPreview.quality?.coarse_flag && <span title={meshPreview.quality.note ?? undefined}>coarse</span>}
              {meshDiagnosticSummary && (
                <span style={{ color: meshDiagnosticSummary.color }} title={meshDiagnosticSummary.detail}>
                  {meshDiagnosticSummary.label}
                </span>
              )}
            </div>
          )}
          {showDeformedShape && deformationAvailable && (
            <DeformationControls
              scale={deformationScale}
              onScaleChange={setDeformationScale}
              animationActive={animationActive}
              onAnimationActiveChange={setAnimationActive}
              animationMode={animationMode}
              onAnimationModeChange={setAnimationMode}
            />
          )}
          {clipEnabled && (
            <ClippingPlaneControls
              axis={clipAxis}
              onAxisChange={cutAcross}
              position={clipPosition}
              onPositionChange={setClipPosition}
              flip={clipFlip}
              onFlipChange={setClipFlip}
            />
          )}
        </ViewerToolbar>
      )}
      {misaligned && (
        <p className="viewer-warning" role="alert">The result coordinates do not match this geometry. The colours may be misplaced.</p>
      )}
      <ViewerOverlays
        viewerState={webglMissing
          ? { status: "error", detail: "This browser could not start WebGL. The rest of the workbench still works." }
          : viewerState}
        fieldProbe={fieldProbe}
        onClearFieldProbe={() => setFieldProbe(null)}
        cadGenerationProgress={cadGenerationProgress}
      />
    </div>
  );
}
