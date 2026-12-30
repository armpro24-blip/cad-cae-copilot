// @vitest-environment happy-dom
import { describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToString } from "react-dom/server";
import { renderHook as mountHook } from "@testing-library/react";
import { Vector3 } from "three";

import { useThreeScene } from "./useThreeScene";

vi.mock("three", async (importOriginal) => ({
  ...await importOriginal<typeof import("three")>(),
  WebGLRenderer: class {
    domElement = document.createElement("canvas");
    setPixelRatio() {}
    setSize() {}
    render() {}
    dispose() {}
  },
}));

/**
 * Lightweight server-render helper.  useEffect does **not** run, but we can
 * at least verify the hook returns the expected ref shape.
 */
function renderHook<T>(hook: () => T): { result: { current: T } } {
  let result: T = undefined as unknown as T;
  function TestComponent() {
    result = hook();
    return null;
  }
  renderToString(createElement(TestComponent));
  return { result: { current: result } };
}

describe("useThreeScene", () => {
  it("keeps an off-center point at target depth under the wheel cursor", () => {
    const hostRef = { current: document.createElement("div") };
    const { result, unmount } = mountHook(() => useThreeScene(hostRef));
    const { cameraRef, controlsRef, rendererRef } = result.current;
    const camera = cameraRef.current!;
    const controls = controlsRef.current!;
    const canvas = rendererRef.current!.domElement;
    canvas.getBoundingClientRect = () => new DOMRect(0, 0, 600, 600);
    camera.updateMatrixWorld();
    const depth = controls.target.clone().project(camera).z;
    const point = new Vector3(0.5, 0, depth).unproject(camera);
    const distance = camera.position.distanceTo(point);

    // happy-dom's WheelEvent omits mouse coordinates.
    const wheel = new WheelEvent("wheel", { deltaY: -120 });
    canvas.dispatchEvent(Object.assign(wheel, { clientX: 450, clientY: 300 }));
    camera.updateMatrixWorld();

    expect(camera.position.distanceTo(point)).toBeLessThan(distance);
    expect(point.project(camera).x).toBeCloseTo(0.5);
    unmount();
  });

  it("returns the expected ref objects", () => {
    const host = document.createElement("div") as HTMLDivElement;
    host.style.width = "800px";
    host.style.height = "600px";
    const hostRef = { current: host };

    const { result } = renderHook(() => useThreeScene(hostRef));

    expect(result.current.sceneRef).toBeDefined();
    expect(result.current.cameraRef).toBeDefined();
    expect(result.current.rendererRef).toBeDefined();
    expect(result.current.controlsRef).toBeDefined();
    expect(result.current.highlightGroupRef).toBeDefined();
    expect(result.current.assemblyGroupRef).toBeDefined();
  });

  it("returns null refs before the effect has run", () => {
    const hostRef = { current: null as HTMLDivElement | null };
    const { result } = renderHook(() => useThreeScene(hostRef));

    // Before mount (or when host is null) the refs are still null.
    expect(result.current.sceneRef.current).toBeNull();
    expect(result.current.cameraRef.current).toBeNull();
  });
});
