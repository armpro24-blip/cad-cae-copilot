import { useEffect } from "react";
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

/** Outline of an earlier geometry drawn over the current model, in the same frame. */
export function useCompareOutline(
  sceneRef: React.RefObject<THREE.Scene | null>,
  glb: ArrayBuffer | null | undefined,
) {
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || !glb) return;
    const outline = new THREE.Group();
    outline.name = "compare-outline";
    const material = new THREE.LineBasicMaterial({ color: 0xf5b14c, depthTest: false, transparent: true, opacity: 0.9 });
    let disposed = false;
    new GLTFLoader().parse(glb, "", ({ scene: before }: { scene: THREE.Group }) => {
      if (disposed) return;
      before.updateMatrixWorld(true);
      before.traverse((node: THREE.Object3D) => {
        if (!(node instanceof THREE.Mesh)) return;
        const lines = new THREE.LineSegments(new THREE.EdgesGeometry(node.geometry, 20), material);
        lines.applyMatrix4(node.matrixWorld);
        lines.renderOrder = 1000;
        outline.add(lines);
        node.geometry.dispose();
      });
      scene.add(outline);
    }, () => undefined);
    return () => {
      disposed = true;
      scene.remove(outline);
      outline.children.forEach((child) => (child as THREE.LineSegments).geometry.dispose());
      material.dispose();
    };
  }, [sceneRef, glb]);
}
