import * as THREE from "three";

import { translateText } from "../../i18n";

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
  const aspect = canvas.width / canvas.height;
  sprite.onBeforeRender = (renderer, _scene, camera) => {
    const height = 44 / (Math.max(1, renderer.domElement.clientHeight) * camera.projectionMatrix.elements[5]);
    sprite.scale.set(aspect * height, height, 1);
    sprite.updateMatrixWorld();
  };
  return sprite;
}
