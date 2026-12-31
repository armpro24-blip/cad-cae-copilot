import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { toCreasedNormals } from "three/examples/jsm/utils/BufferGeometryUtils.js";

import type { ComparisonChange } from "../../api";
import { fitCameraToObject } from "./camera";
import { useThreeScene } from "./hooks";

/** Blue and orange stay apart for colour-blind readers, unlike green and red. */
export const NEW_COLOUR = "#5aa9f0";
export const OLD_COLOUR = "#f0913c";

function unpack(packed: string): THREE.BufferGeometry {
  const bytes = Uint8Array.from(atob(packed), (c) => c.charCodeAt(0));
  return new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(new Float32Array(bytes.buffer), 3));
}

function surface(packed: string, color: string, opacity = 1): THREE.Mesh {
  const flat = unpack(packed);
  const mesh = new THREE.Mesh(toCreasedNormals(flat, 0.5), new THREE.MeshStandardMaterial({
    color, opacity, transparent: opacity < 1, depthWrite: opacity === 1, side: THREE.DoubleSide, roughness: 0.75,
    polygonOffset: true, polygonOffsetFactor: opacity < 1 ? 2 : 1, polygonOffsetUnits: 1, // keeps the edges on top
  }));
  flat.dispose();
  return mesh;
}

type Props = { same: string; edges: string; changes: ComparisonChange[]; picked: number | null };

/** The new part in grey, with what is new in blue and what is gone in orange. */
export function DifferenceView({ same, edges, changes, picked }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const { sceneRef, cameraRef, controlsRef } = useThreeScene(host);
  const model = useRef<{ root: THREE.Group; base: THREE.Mesh | null; spots: THREE.Group[] } | null>(null);
  const key = useMemo(() => ({ same, edges, changes }), [same, edges, changes]);

  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene || !cameraRef.current || !controlsRef.current) return;
    const root = new THREE.Group();
    root.rotation.x = -Math.PI / 2; // CAD files point up along Z
    const base = key.same ? surface(key.same, "#b9bec5") : null;
    if (base) root.add(base);
    const spots = key.changes.map((change) => {
      const spot = new THREE.Group();
      if (change.new) spot.add(surface(change.new, NEW_COLOUR));
      if (change.gone) spot.add(surface(change.gone, OLD_COLOUR, 0.65));
      root.add(spot);
      return spot;
    });
    root.add(new THREE.LineSegments(unpack(key.edges), new THREE.LineBasicMaterial({ color: "#0c0f13", transparent: true, opacity: 0.6 })));
    scene.add(root);
    model.current = { root, base, spots };
    fitCameraToObject(cameraRef.current, controlsRef.current, root);
    return () => {
      scene.remove(root);
      root.traverse((node) => {
        if (node instanceof THREE.Mesh || node instanceof THREE.LineSegments) {
          node.geometry.dispose();
          (node.material as THREE.Material).dispose();
        }
      });
      model.current = null;
    };
  }, [key, sceneRef, cameraRef, controlsRef]);

  useEffect(() => {
    const camera = cameraRef.current;
    const controls = controlsRef.current;
    if (!model.current || !camera || !controls) return;
    const { root, base, spots } = model.current;
    spots.forEach((spot, number) => { spot.visible = picked === null || picked === number; });
    if (base) {
      // A change inside the part, such as a deeper hole, is seen through the rest.
      const material = base.material as THREE.MeshStandardMaterial;
      Object.assign(material, { opacity: picked === null ? 1 : 0.3, transparent: picked !== null, depthWrite: picked === null, needsUpdate: true });
    }
    const direction = camera.position.clone().sub(controls.target);
    if (picked === null) {
      fitCameraToObject(camera, controls, root, direction);
      return;
    }
    // Keep enough around a small change to see where on the part it is.
    const whole = new THREE.Box3().setFromObject(root).getSize(new THREE.Vector3()).length();
    const box = new THREE.Box3().setFromObject(spots[picked]);
    const grown = box.getSize(new THREE.Vector3()).max(new THREE.Vector3().setScalar(whole * 0.12));
    const frame = new THREE.Mesh(new THREE.BoxGeometry(grown.x, grown.y, grown.z));
    frame.position.copy(box.getCenter(new THREE.Vector3()));
    fitCameraToObject(camera, controls, frame, direction);
    frame.geometry.dispose();
  }, [picked, key, cameraRef, controlsRef]);

  return <div ref={host} className="wb-diff-view" role="img" aria-label="Both files in one view" />;
}
