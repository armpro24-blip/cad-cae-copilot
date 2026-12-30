import { useEffect, useRef, useState } from "react";
import * as THREE from "three";

import type { FieldOverlayConfig, SolverFieldDescriptor } from "../../../types";
import { applyFieldColors } from "../fieldColors";
import { hasVtuScalars } from "../resultFields";

/**
 * Paint the active solver field on the loaded object, and restore the CAD
 * materials when no field is active. Only FRD or VTU data is painted. Returns
 * true when the result coordinates do not match the displayed geometry.
 */
export function useFieldColorOverlay(
  objectRef: React.MutableRefObject<THREE.Object3D | null>,
  fieldDescriptor: SolverFieldDescriptor | null | undefined,
  config: FieldOverlayConfig | null | undefined,
  objectReadyKey: number,
): boolean {
  const cadMaterials = useRef(new Map<THREE.Mesh, THREE.Material | THREE.Material[]>());
  const [misaligned, setMisaligned] = useState(false);

  // A newly loaded object brings its own materials.
  useEffect(() => { cadMaterials.current.clear(); }, [objectReadyKey]);

  useEffect(() => {
    const object = objectRef.current;
    const saved = cadMaterials.current;
    const descriptor = fieldDescriptor;
    if (
      !object || !descriptor || descriptor.format !== "vertex_json" ||
      (descriptor.source !== "frd" && !hasVtuScalars(descriptor)) ||
      !descriptor.values?.length || !descriptor.node_coords?.length
    ) {
      saved.forEach((material, mesh) => { mesh.material = material; });
      setMisaligned(false);
      return;
    }

    object.traverse((node) => {
      if (node instanceof THREE.Mesh && !saved.has(node)) saved.set(node, node.material);
    });
    const { bboxStatus } = applyFieldColors(
      object,
      descriptor.values,
      descriptor.node_coords,
      descriptor.min_value,
      descriptor.max_value,
      config?.colormap ?? descriptor.colormap,
      config ?? null,
    );
    setMisaligned(bboxStatus === "suspicious");
  }, [objectReadyKey, fieldDescriptor, config, objectRef]);

  return misaligned;
}
