import { useEffect, useRef } from "react";
import * as THREE from "three";

import { api } from "../../../api";
import type { PickedFace } from "../../../appTypes";
import { displayToModelPoint, type DisplayTransform } from "../../viewer/coordinateFrames";

/**
 * Validate and coerce a raw pick-face API response into a safe PickedFace.
 * Returns null when the response is malformed or missing required fields.
 */
export function validatePickFaceResponse(data: unknown): PickedFace | null {
  if (!data || typeof data !== "object") return null;
  const d = data as Record<string, unknown>;

  if (typeof d.pointer !== "string" || d.pointer.length === 0) return null;

  const pointer = d.pointer;
  const label = typeof d.label === "string" && d.label.length > 0 ? d.label : pointer;
  const surface_type = typeof d.surface_type === "string" ? d.surface_type : "unknown";
  const roles = Array.isArray(d.roles) ? d.roles.filter((r): r is string => typeof r === "string") : [];

  return { pointer, label, surface_type, roles };
}

/**
 * Raycast click handler for face picking. Shift/Ctrl adds to the selection.
 *
 * - Fast path: if the hit primitive is already mapped to a B-Rep face via
 *   `primitiveFaceRef`, resolve locally.
 * - Fallback: convert the hit point to model coordinates and call the backend
 *   `pickFace` endpoint.
 */
export function useFacePicker(
  hostRef: React.RefObject<HTMLDivElement | null>,
  objectRef: React.RefObject<THREE.Object3D | null>,
  cameraRef: React.RefObject<THREE.PerspectiveCamera | null>,
  primitiveFaceRef: React.MutableRefObject<Map<THREE.Object3D, PickedFace>>,
  displayTransformRef: React.MutableRefObject<DisplayTransform>,
  projectId: string | null | undefined,
  onPick: (face: PickedFace, additive: boolean) => void,
  onPickNothing: () => void,
) {
  // Stable callback refs.
  const onPickRef = useRef(onPick);
  const onPickNothingRef = useRef(onPickNothing);
  onPickRef.current = onPick;
  onPickNothingRef.current = onPickNothing;

  useEffect(() => {
    const host = hostRef.current;
    const camera = cameraRef.current;
    if (!host || !camera) return;

    const raycaster = new THREE.Raycaster();
    const mouse = new THREE.Vector2();

    const onClick = (event: MouseEvent) => {
      const object3d = objectRef.current;
      if (!host || !object3d || !projectId) return;

      const additive = event.shiftKey || event.ctrlKey || event.metaKey;
      const rect = host.getBoundingClientRect();
      mouse.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
      mouse.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(mouse, camera);

      const pickTargets = object3d instanceof THREE.Mesh ? [object3d] : object3d.children;
      const intersects = raycaster.intersectObjects(pickTargets, true);
      if (intersects.length === 0) {
        if (!additive) onPickNothingRef.current();
        return;
      }

      const hit = intersects[0];
      const mappedFace = primitiveFaceRef.current.get(hit.object);
      if (mappedFace) {
        onPickRef.current(mappedFace, additive);
        return;
      }

      const pt = displayToModelPoint(hit.point, displayTransformRef.current);
      api
        .pickFace(projectId, pt.x, pt.y, pt.z)
        .then((data) => {
          const face = validatePickFaceResponse(data);
          if (face) onPickRef.current(face, additive);
        })
        .catch(() => undefined);
    };

    host.addEventListener("click", onClick);
    return () => {
      host.removeEventListener("click", onClick);
    };
  }, [hostRef, cameraRef, objectRef, primitiveFaceRef, displayTransformRef, projectId]);
}
