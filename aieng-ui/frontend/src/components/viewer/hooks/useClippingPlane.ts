import { useEffect } from "react";
import * as THREE from "three";

import type { FieldOverlayConfig, SolverFieldDescriptor } from "../../../types";
import type { ClipAxis } from "../clippingPlane";
import {
  applyClippingPlane,
  buildClipCap,
  buildClipPlane,
  disposeClipCap,
  removeClippingPlane,
} from "../clippingPlane";

/**
 * Manage an axis-aligned clipping plane for the loaded model.
 *
 * When enabled, every mesh material under `objectRef` is clipped by the plane,
 * and the cut is filled, showing the active field on it. Disabling restores
 * materials and removes the fill.
 */
export function useClippingPlane(
  rendererRef: React.MutableRefObject<THREE.WebGLRenderer | null>,
  sceneRef: React.MutableRefObject<THREE.Scene | null>,
  objectRef: React.MutableRefObject<THREE.Object3D | null>,
  fieldDescriptor: SolverFieldDescriptor | null | undefined,
  config: FieldOverlayConfig | null | undefined,
  enabled: boolean,
  axis: ClipAxis,
  position: number,
  flip: boolean,
  objectReadyKey: number,
) {
  useEffect(() => {
    const renderer = rendererRef.current;
    const scene = sceneRef.current;
    const object = objectRef.current;
    if (!renderer || !scene || !object) return;

    if (!enabled) {
      renderer.localClippingEnabled = false;
      removeClippingPlane(object);
      return;
    }

    const plane = buildClipPlane(object, axis, position, flip);
    applyClippingPlane(object, plane);
    renderer.localClippingEnabled = true;
    const cap = buildClipCap(object, axis, position, plane, fieldDescriptor, config);
    if (cap) scene.add(cap);

    return () => {
      renderer.localClippingEnabled = false;
      removeClippingPlane(object);
      if (cap) {
        scene.remove(cap);
        disposeClipCap(cap);
      }
    };
    // Rebuild whenever the object, clip parameters, active field, or legend
    // controls change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    enabled,
    axis,
    position,
    flip,
    objectReadyKey,
    fieldDescriptor?.field_name,
    fieldDescriptor?.project_id,
    fieldDescriptor?.values,
    fieldDescriptor?.node_coords,
    fieldDescriptor?.min_value,
    fieldDescriptor?.max_value,
    fieldDescriptor?.colormap,
    config?.colormap,
    config?.clampMin,
    config?.clampMax,
    config?.bands,
    config?.thresholdMin,
    config?.thresholdMax,
  ]);
}
