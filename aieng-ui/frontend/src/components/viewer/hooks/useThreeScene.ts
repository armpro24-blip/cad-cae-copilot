import { useEffect, useRef } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { layoutLabels } from "../labelSprite";

// OrbitControls is imported as a value (constructor).  We alias the instance
// type so we can store it in a ref without tripping over the namespace/type
// duality that some @types/three versions emit.
type OrbitControlsInstance = InstanceType<typeof OrbitControls>;

/**
 * Initialise and manage the Three.js scene lifecycle:
 * - Scene, camera, renderer, orbit controls
 * - Lighting, grid helper
 * - Resize handling (ResizeObserver + window resize)
 * - Animation loop (requestAnimationFrame)
 *
 * Returns refs for all created objects so sibling hooks can read them
 * without causing re-renders.
 */
export function useThreeScene(
  hostRef: React.RefObject<HTMLDivElement | null>,
  onUnavailable?: () => void,
) {
  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const controlsRef = useRef<OrbitControlsInstance | null>(null);
  const highlightGroupRef = useRef<THREE.Group | null>(null);
  const assemblyGroupRef = useRef<THREE.Group | null>(null);
  const markerGroupRef = useRef<THREE.Group | null>(null);
  const caeSetupGroupRef = useRef<THREE.Group | null>(null);
  const fieldRegionGroupRef = useRef<THREE.Group | null>(null);
  const meshPreviewGroupRef = useRef<THREE.Group | null>(null);
  const deformedGroupRef = useRef<THREE.Group | null>(null);

  useEffect(() => {
    if (!hostRef.current) return;
    const host = hostRef.current;

    const getHostSize = () => ({
      width: Math.max(host.clientWidth, 1),
      height: Math.max(host.clientHeight, 1),
    });

    // Without WebGL the refs stay null and every viewer hook stands down, so the
    // rest of the workbench keeps working.
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, stencil: true });
    } catch {
      onUnavailable?.();
      return;
    }

    // ── Scene ──
    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#2a2a2a");
    sceneRef.current = scene;

    // ── Overlay groups ──
    const highlightGroup = new THREE.Group();
    highlightGroup.name = "pointer-highlights";
    scene.add(highlightGroup);
    highlightGroupRef.current = highlightGroup;

    const assemblyGroup = new THREE.Group();
    assemblyGroup.name = "assembly-check-group";
    scene.add(assemblyGroup);
    assemblyGroupRef.current = assemblyGroup;

    const markerGroup = new THREE.Group();
    markerGroup.name = "field-marker-group";
    scene.add(markerGroup);
    markerGroupRef.current = markerGroup;

    const caeSetupGroup = new THREE.Group();
    caeSetupGroup.name = "cae-setup-group";
    scene.add(caeSetupGroup);
    caeSetupGroupRef.current = caeSetupGroup;

    const fieldRegionGroup = new THREE.Group();
    fieldRegionGroup.name = "field-region-group";
    scene.add(fieldRegionGroup);
    fieldRegionGroupRef.current = fieldRegionGroup;
    scene.onBeforeRender = ({ domElement }, _scene, camera) => {
      layoutLabels(camera, domElement.clientWidth, domElement.clientHeight, [markerGroup, caeSetupGroup, fieldRegionGroup]);
    };

    const meshPreviewGroup = new THREE.Group();
    meshPreviewGroup.name = "mesh-preview-group";
    scene.add(meshPreviewGroup);
    meshPreviewGroupRef.current = meshPreviewGroup;

    const deformedGroup = new THREE.Group();
    deformedGroup.name = "deformed-shape-group";
    scene.add(deformedGroup);
    deformedGroupRef.current = deformedGroup;

    // ── Camera ──
    const initialSize = getHostSize();
    const camera = new THREE.PerspectiveCamera(45, initialSize.width / initialSize.height, 0.1, 1000);
    camera.position.set(3, 3, 5);
    cameraRef.current = camera;

    // ── Renderer ──
    renderer.setPixelRatio(window.devicePixelRatio);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.setSize(initialSize.width, initialSize.height, false);
    host.innerHTML = "";
    host.appendChild(renderer.domElement);
    rendererRef.current = renderer;

    // ── Controls ──
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.zoomToCursor = true;
    controls.target.set(0.5, 0.5, 0.5);
    controlsRef.current = controls;

    // Releasing an orbit or pan also fires a click; only a still press selects.
    let pressed: { x: number; y: number } | null = null;
    const onPress = (event: PointerEvent) => { pressed = { x: event.clientX, y: event.clientY }; };
    const dropDragClick = (event: MouseEvent) => {
      if (pressed && Math.hypot(event.clientX - pressed.x, event.clientY - pressed.y) > 4) event.stopImmediatePropagation();
    };
    host.addEventListener("pointerdown", onPress, true);
    host.addEventListener("click", dropDragClick, true);

    // ── Lights ──
    scene.add(new THREE.AmbientLight(0xffffff, 0.6));
    const dirLight = new THREE.DirectionalLight(0xffffff, 1.2);
    dirLight.position.set(5, 10, 7);
    scene.add(dirLight);
    const fillLight = new THREE.DirectionalLight(0xffffff, 0.4);
    fillLight.position.set(-6, 4, -5);
    scene.add(fillLight);

    // ── Resize ──
    const onResize = () => {
      const size = getHostSize();
      camera.aspect = size.width / size.height;
      camera.updateProjectionMatrix();
      renderer.setSize(size.width, size.height, false);
    };
    const resizeObserver = new ResizeObserver(() => onResize());
    resizeObserver.observe(host);
    window.addEventListener("resize", onResize);

    // ── Animation loop ──
    let frame = 0;
    const animate = () => {
      controls.update();
      renderer.render(scene, camera);
      frame = requestAnimationFrame(animate);
    };
    animate();

    // ── Cleanup ──
    return () => {
      resizeObserver.disconnect();
      window.removeEventListener("resize", onResize);
      cancelAnimationFrame(frame);
      host.removeEventListener("pointerdown", onPress, true);
      host.removeEventListener("click", dropDragClick, true);
      controls.dispose();
      renderer.dispose();
      host.innerHTML = "";
      sceneRef.current = null;
      highlightGroupRef.current = null;
      assemblyGroupRef.current = null;
      markerGroupRef.current = null;
      caeSetupGroupRef.current = null;
      fieldRegionGroupRef.current = null;
      meshPreviewGroupRef.current = null;
      deformedGroupRef.current = null;
      cameraRef.current = null;
      rendererRef.current = null;
      controlsRef.current = null;
    };
  }, [hostRef]);

  return {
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
  };
}
