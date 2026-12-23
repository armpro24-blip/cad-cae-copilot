import * as THREE from "three";

const owners = new WeakMap<THREE.Object3D, (resource: THREE.Material | THREE.BufferGeometry) => void>();

/** Register a newly allocated colour material or refined geometry with its loaded asset, if owned. */
export function registerAssetResource(object: THREE.Object3D, resource: THREE.Material | THREE.BufferGeometry): void {
  owners.get(object)?.(resource);
}

/** Retain a loader result's resources without acquiring later borrowed references. */
export function ownedAssetResources(object: THREE.Object3D): { capture(): void; dispose(): void } {
  const geometries = new Set<THREE.BufferGeometry>();
  const materials = new Set<THREE.Material>();
  const textures = new Set<THREE.Texture>();
  const instancedMeshes = new Set<THREE.InstancedMesh>();
  // Instance buffers belong to the initially loaded mesh, not its shared geometry.
  object.traverse((node) => {
    if (node instanceof THREE.InstancedMesh) instancedMeshes.add(node);
  });
  const ownMaterial = (material: THREE.Material) => {
    materials.add(material);
    for (const value of Object.values(material)) {
      if (value instanceof THREE.Texture) textures.add(value);
    }
  };
  const capture = () => {
    object.traverse((node) => {
      if (!(node instanceof THREE.Mesh || node instanceof THREE.Line || node instanceof THREE.Points)) return;
      geometries.add(node.geometry);
      for (const material of Array.isArray(node.material) ? node.material : [node.material]) ownMaterial(material);
    });
  };
  capture();
  owners.set(object, (resource) => {
    if (resource instanceof THREE.BufferGeometry) geometries.add(resource);
    else ownMaterial(resource);
  });
  return {
    capture,
    dispose() {
      owners.delete(object);
      for (const mesh of instancedMeshes) mesh.dispose();
      // Texture source images can be shared outside this asset; do not close them.
      for (const texture of textures) texture.dispose();
      for (const material of materials) material.dispose();
      for (const geometry of geometries) geometry.dispose();
      textures.clear();
      materials.clear();
      geometries.clear();
      instancedMeshes.clear();
    },
  };
}
