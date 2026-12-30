import * as THREE from "three";

import { translateText } from "../../i18n";

const HEIGHT = 22;
const GAP = 3;

/** A callout of constant size on screen: 22 CSS pixels high at any zoom, model unit or pixel ratio. */
export function createLabelSprite(label: string): THREE.Sprite {
  const text = translateText(label);
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  const material = new THREE.SpriteMaterial({ transparent: true, depthTest: false, sizeAttenuation: false });
  const sprite = new THREE.Sprite(material);
  sprite.center.set(0.5, -0.35);
  sprite.renderOrder = 1200;
  if (!ctx) {
    // Test environments have no 2D canvas.
    material.opacity = 0;
    return sprite;
  }
  const font = "600 34px Inter, 'Segoe UI', sans-serif";
  ctx.font = font;
  canvas.width = Math.ceil(ctx.measureText(text).width) + 32;
  canvas.height = 64;
  ctx.fillStyle = "rgba(28, 28, 28, 0.85)";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.font = font; // Resizing a canvas resets its state.
  ctx.fillStyle = "#f0f0f0";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, canvas.width / 2, canvas.height / 2 + 2);
  material.map = new THREE.CanvasTexture(canvas);
  return sprite;
}

/** After Three updates world matrices, place overlay callouts in CSS pixels without moving anchors. */
export function layoutLabels(camera: THREE.Camera, width: number, height: number, overlays: THREE.Group[]) {
  const placed: { x: number; y: number; halfWidth: number }[] = [];
  const point = new THREE.Vector3();
  const scale = 2 * HEIGHT / (Math.max(1, height) * camera.projectionMatrix.elements[5]);
  function place(sprite: THREE.Object3D) {
    if (!(sprite instanceof THREE.Sprite) || !sprite.material.map) return;
    const canvas = sprite.material.map.image as HTMLCanvasElement;
    const aspect = canvas.width / canvas.height;
    sprite.scale.set(aspect * scale, scale, 1);
    sprite.updateMatrixWorld();
    point.setFromMatrixPosition(sprite.matrixWorld).project(camera);
    sprite.center.y = -0.35;
    if (Math.abs(point.z) > 1 || Math.abs(point.x) > 1 || Math.abs(point.y) > 1) return;

    const x = (1 + point.x) * width / 2;
    const anchorY = (1 - point.y) * height / 2;
    const halfWidth = aspect * HEIGHT / 2;
    // An optional value is shown when there is room for it. Its marker stays, and the browser lists it.
    if (sprite.userData.optional) {
      const y = anchorY - 0.85 * HEIGHT;
      const crowded = placed.some(p => Math.abs(x - p.x) < halfWidth + p.halfWidth + GAP &&
        Math.abs(y - p.y) < 2 * HEIGHT);
      sprite.material.opacity = crowded ? 0 : 1;
      if (!crowded) placed.push({ x, y, halfWidth });
      return;
    }
    // Prefer the usual position above, then below, then progressively farther rows.
    for (let offset = 0.85 * HEIGHT; offset <= height; offset += HEIGHT + GAP) {
      for (const y of [anchorY - offset, anchorY + offset]) {
        if (y < HEIGHT / 2 || y > height - HEIGHT / 2) continue;
        if (placed.some(p => Math.abs(x - p.x) < halfWidth + p.halfWidth + GAP &&
            Math.abs(y - p.y) < HEIGHT + GAP)) continue;
        sprite.center.y = 0.5 + (y - anchorY) / HEIGHT;
        placed.push({ x, y, halfWidth });
        return;
      }
    }
  }
  for (const group of overlays) group.traverseVisible(place);
}
