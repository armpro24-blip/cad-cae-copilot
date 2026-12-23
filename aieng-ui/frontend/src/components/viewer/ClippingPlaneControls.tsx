import type { ClipAxis } from "./clippingPlane";

type ClippingPlaneControlsProps = {
  axis: ClipAxis;
  onAxisChange(axis: ClipAxis): void;
  position: number;
  onPositionChange(position: number): void;
  flip: boolean;
  onFlipChange(flip: boolean): void;
};

/** Axis, position and side of the section plane; shown while that tool is on. */
export function ClippingPlaneControls({
  axis, onAxisChange, position, onPositionChange, flip, onFlipChange,
}: ClippingPlaneControlsProps) {
  return (
    <div className="viewer-dock">
      <strong>Section plane</strong>
      {(["x", "y", "z"] as ClipAxis[]).map((name) => (
        <button
          key={name}
          type="button"
          aria-pressed={axis === name}
          aria-label={`Set clip axis to ${name}`}
          onClick={() => onAxisChange(name)}
        >
          {name.toUpperCase()}
        </button>
      ))}
      <input
        type="range"
        min={0}
        max={1}
        step={0.005}
        value={position}
        onChange={(event) => onPositionChange(parseFloat(event.target.value))}
        aria-label="Clipping plane position"
      />
      <span className="wb-num">{(position * 100).toFixed(0)}%</span>
      <button type="button" aria-pressed={flip} onClick={() => onFlipChange(!flip)}>Flip side</button>
    </div>
  );
}
