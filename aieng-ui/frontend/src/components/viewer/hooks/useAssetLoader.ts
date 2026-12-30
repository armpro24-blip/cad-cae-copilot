import { useEffect, useRef } from "react";
import * as THREE from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

import { api } from "../../../api";
import type { ViewerLoadState } from "../../../appTypes";
import { resolveAssetFormat } from "../../../appUtils";
import { fitCameraToObject } from "../../viewer/camera";
import { ownedAssetResources } from "../assetResources";
import { addCadEdges } from "../cadEdges";
import { assetDisplayTransforms, deriveGlbScale, inGlbFrame } from "../coordinateFrames";

// Metallic GLBs get little diffuse light and have no environment to reflect.
// Keep this view-space key on the CAD materials, not field or highlight overlays.
function lightCadMesh(node: THREE.Object3D) {
  if (!(node instanceof THREE.Mesh)) return;
  for (const material of Array.isArray(node.material) ? node.material : [node.material]) {
    if (!(material instanceof THREE.MeshStandardMaterial) || material.metalness === 0) continue;
    material.onBeforeCompile = (shader) => {
      shader.fragmentShader = shader.fragmentShader.replace(
        "#include <opaque_fragment>",
        `
        float facing = max(normal.z, 0.0);
        // Scale all channels together and ease off on already bright colours.
        float peak = max(max(diffuseColor.r, diffuseColor.g), diffuseColor.b);
        outgoingLight += diffuseColor.rgb * metalnessFactor * (0.12 + facing * facing) / (0.4 + 1.65 * peak);
        #include <opaque_fragment>
        `,
      );
    };
  }
}

export type ViewerState = {
  status: ViewerLoadState;
  detail: string;
  assetUrl?: string | null;
  assetFormat?: string | null;
};

/**
 * Load a GLB or STL preview asset into the scene, fit the camera, and report
 * load state. Result fields are painted by `useFieldColorOverlay`, so switching
 * a field neither reloads the asset nor moves the camera.
 */
export function useAssetLoader(
  sceneRef: React.RefObject<THREE.Scene | null>,
  cameraRef: React.RefObject<THREE.PerspectiveCamera | null>,
  controlsRef: React.RefObject<{ target: THREE.Vector3; update(): void } | null>,
  objectRef: React.MutableRefObject<THREE.Object3D | null>,
  assetUrl: string | null | undefined,
  assetFormat: string | null | undefined,
  onObjectReady: () => void,
  setViewerState: (state: ViewerState) => void,
) {
  // Stable callback refs so the effect can read the latest callbacks
  // without adding them to the dependency array.
  const onObjectReadyRef = useRef(onObjectReady);
  const setViewerStateRef = useRef(setViewerState);
  onObjectReadyRef.current = onObjectReady;
  setViewerStateRef.current = setViewerState;

  useEffect(() => {
    const scene = sceneRef.current;
    const camera = cameraRef.current;
    const controls = controlsRef.current;
    if (!scene || !camera || !controls) return;

    let object3d: THREE.Object3D | null = null;
    let disposeObject: (() => void) | null = null;
    let isDisposed = false;

    const setSafeViewerState = (status: ViewerLoadState, detail: string) => {
      if (!isDisposed) {
        setViewerStateRef.current({ status, detail });
      }
    };

    const resolvedFormat = resolveAssetFormat(assetUrl, assetFormat);

    const attachObject = (nextObject: THREE.Object3D) => {
      if (!isDisposed) addCadEdges(nextObject);
      const resources = ownedAssetResources(nextObject);
      if (isDisposed) {
        resources.dispose();
        return;
      }
      if (object3d) scene.remove(object3d);
      disposeObject?.();
      object3d = nextObject;
      disposeObject = resources.dispose;
      objectRef.current = nextObject;
      if (resolvedFormat === "glb") {
        assetDisplayTransforms.set(nextObject, { isGlb: true, scale: deriveGlbScale(nextObject, null) });
      }

      nextObject.traverse(lightCadMesh);
      scene.add(nextObject);

      if (!fitCameraToObject(camera, controls, nextObject)) {
        setSafeViewerState("error", "Preview asset missing valid geometry bounds, cannot position camera");
        return;
      }

      setViewerStateRef.current({ status: "ready", detail: "", assetUrl, assetFormat });
      onObjectReadyRef.current();
    };

    if (assetUrl && resolvedFormat) {
      const absoluteUrl = assetUrl.startsWith("http") ? assetUrl : `${api.base}${assetUrl}`;
      setSafeViewerState("loading", `Loading ${resolvedFormat.toUpperCase()} preview asset`);

      if (resolvedFormat === "glb") {
        new GLTFLoader().load(
          absoluteUrl,
          (gltf: { scene: THREE.Object3D; asset?: { generator?: string } }) => {
            attachObject(inGlbFrame(gltf));
          },
          undefined,
          (error: unknown) => {
            const detail = error instanceof Error ? error.message : "GLB preview asset failed to load";
            setSafeViewerState("error", detail);
          },
        );
      } else if (resolvedFormat === "stl") {
        new STLLoader().load(
          absoluteUrl,
          (geometry: THREE.BufferGeometry) => {
            if (isDisposed) {
              geometry.dispose();
              return;
            }
            geometry.computeVertexNormals();
            const mesh = new THREE.Mesh(
              geometry,
              new THREE.MeshStandardMaterial({ color: 0xaaaaaa, metalness: 0.15, roughness: 0.6 }),
            );
            attachObject(mesh);
          },
          undefined,
          (error: unknown) => {
            const detail = error instanceof Error ? error.message : "STL preview asset failed to load";
            setSafeViewerState("error", detail);
          },
        );
      }
    } else if (assetUrl && !resolvedFormat) {
      setSafeViewerState("error", "Preview asset format not recognized");
    } else {
      setSafeViewerState("idle", "Waiting for preview asset");
    }

    return () => {
      isDisposed = true;
      if (object3d) {
        scene.remove(object3d);
      }
      disposeObject?.();
      objectRef.current = null;
    };
  }, [assetFormat, assetUrl, sceneRef, cameraRef, controlsRef, objectRef]);
}
