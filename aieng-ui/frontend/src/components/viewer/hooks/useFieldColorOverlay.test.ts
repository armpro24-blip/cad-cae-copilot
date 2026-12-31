/**
 * @vitest-environment happy-dom
 */
import { afterEach, expect, it } from "vitest";
import { cleanup, renderHook } from "@testing-library/react";
import * as THREE from "three";

import type { FieldOverlayConfig, SolverFieldDescriptor } from "../../../types";
import { useFieldColorOverlay } from "./useFieldColorOverlay";

afterEach(cleanup);

const FIELD: SolverFieldDescriptor = {
  project_id: "p1", field_name: "von_mises", format: "vertex_json", basis: null, source: "frd",
  min_value: 0, max_value: 100, unit: "MPa", colormap: "grayscale",
  values: [0, 50, 100, 50], node_coords: [[0, 0, 0], [40, 0, 0], [0, 30, 0], [0, 0, 20]],
};
const CORNERS = FIELD.node_coords!;

function mount(field: SolverFieldDescriptor | null) {
  const geometry = new THREE.BufferGeometry();
  const [origin, x, y, z] = CORNERS;
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(
    [origin, y, x, origin, x, z, origin, z, y, x, y, z].flat(), 3));
  const cadMaterial = new THREE.MeshStandardMaterial();
  const mesh = new THREE.Mesh(geometry, cadMaterial);
  const objectRef = { current: mesh as THREE.Object3D };
  type Props = { field: SolverFieldDescriptor | null; config?: FieldOverlayConfig | null };
  const hook = renderHook(
    ({ field, config = null }: Props) => useFieldColorOverlay(objectRef, field, config, 1),
    { initialProps: { field } as Props },
  );
  // Painting may refine the triangles, so read the colour at a position.
  const reds = () => CORNERS.map((corner) => {
    const position = mesh.geometry.getAttribute("position");
    const at = Array.from({ length: position.count }, (_, i) => i)
      .find((i) => new THREE.Vector3().fromBufferAttribute(position, i).distanceTo(new THREE.Vector3(...corner)) < 1e-3)!;
    return mesh.geometry.getAttribute("color").getX(at);
  });
  return { ...hook, mesh, cadMaterial, reds };
}

it("repaints when values, coordinates or legend settings change", () => {
  const { rerender, reds } = mount(FIELD);
  expect(reds()).toEqual([0, 0.5, 1, 0.5]);
  rerender({ field: { ...FIELD, values: [0, 25, 100, 50] } });
  expect(reds()).toEqual([0, 0.25, 1, 0.5]);
  rerender({ field: { ...FIELD, node_coords: [CORNERS[2], CORNERS[1], CORNERS[0], CORNERS[3]] } });
  expect(reds()).toEqual([1, 0.5, 0, 0.5]);
  rerender({ field: FIELD, config: { clampMax: 50 } });
  expect(reds()).toEqual([0, 1, 1, 1]);
});

it("returns to the CAD materials when no field is shown", () => {
  const { rerender, mesh, cadMaterial } = mount(FIELD);
  expect(mesh.material).not.toBe(cadMaterial);
  rerender({ field: { ...FIELD, values: [0, 25, 100, 50] } });
  rerender({ field: null });
  expect(mesh.material).toBe(cadMaterial);
});

it("paints VTU point scalars but clears incomplete or preview data", () => {
  const field = { ...FIELD, source: "vtu", basis: "vtu_point_data" } as const;
  const { rerender, mesh, cadMaterial, reds } = mount(field);
  expect(reds()).toEqual([0, 0.5, 1, 0.5]);
  rerender({ field: { ...field, values: [0] } });
  expect(mesh.material).toBe(cadMaterial);
  rerender({ field: { ...field, basis: "y_normalized" } });
  expect(mesh.material).toBe(cadMaterial);
});

it("never paints synthetic values", () => {
  const { mesh, cadMaterial } = mount({ ...FIELD, source: "synthetic" });
  expect(mesh.material).toBe(cadMaterial);
});

it("reports result coordinates that do not match the geometry", () => {
  const { result, rerender } = mount(FIELD);
  expect(result.current).toBe(false);
  rerender({ field: { ...FIELD, node_coords: CORNERS.map(([x, y, z]) => [x + 900, y, z] as [number, number, number]) } });
  expect(result.current).toBe(true);
});
