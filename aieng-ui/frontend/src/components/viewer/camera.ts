import * as THREE from "three";

// Look across the broad face of plates, leaving a vertical component
// for normal loads. Keep a three-quarter view for solid parts.
function defaultDirection(size: THREE.Vector3) {
  const back = new THREE.Vector3(1, 0.7, 1);
  if (size.z < Math.min(size.x, size.y) * 0.4) back.set(0, -0.8, 1);
  else if (size.y < Math.min(size.x, size.z) * 0.4) back.set(0, 1, 0.8);
  else if (size.x < Math.min(size.y, size.z) * 0.4) back.set(1, 0.8, 0);
  return back;
}

// Closest position along `direction` that keeps the whole box in view.
function fitOffset(size: THREE.Vector3, direction: THREE.Vector3, aspect: number, tanHalfFov: number) {
  const back = direction.clone().normalize();
  const right = new THREE.Vector3(0, 1, 0).cross(back);
  if (right.lengthSq() < 1e-6) right.set(1, 0, 0);
  right.normalize();
  const up = back.clone().cross(right);

  // Solve the perspective fit for each corner at its own depth.
  let distance = 0;
  for (const x of [-0.5, 0.5]) {
    for (const y of [-0.5, 0.5]) {
      for (const z of [-0.5, 0.5]) {
        const corner = new THREE.Vector3(x, y, z).multiply(size);
        const extent = Math.max(Math.abs(corner.dot(right)) / aspect, Math.abs(corner.dot(up)));
        distance = Math.max(distance, corner.dot(back) + extent / (0.8 * tanHalfFov));
      }
    }
  }
  return back.multiplyScalar(distance);
}

// Frame the camera around an object so it fills the view. Returns false when the
// object has no valid bounds (so the caller can surface a load error).
export function fitCameraToObject(
  camera: THREE.PerspectiveCamera,
  controls: { target: THREE.Vector3; update(): void },
  object: THREE.Object3D,
  direction?: THREE.Vector3,
): boolean {
  const bounds = new THREE.Box3().setFromObject(object);
  if (bounds.isEmpty()) return false;

  const center = bounds.getCenter(new THREE.Vector3());
  const size = bounds.getSize(new THREE.Vector3());
  const maxDimension = Math.max(size.x, size.y, size.z);
  if (!Number.isFinite(maxDimension) || maxDimension <= 0) return false;
  const tanHalfFov = Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2);
  const offset = fitOffset(size, direction ?? defaultDirection(size), camera.aspect, tanHalfFov);
  const distance = offset.length();

  camera.near = Math.max(distance / 100, 1e-5);
  camera.far = Math.max(distance * 100, camera.near * 1000);
  camera.position.copy(center).add(offset);
  camera.lookAt(center);
  camera.updateProjectionMatrix();

  controls.target.copy(center);
  controls.update();
  return true;
}
