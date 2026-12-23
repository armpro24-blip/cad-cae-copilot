type DeformationControlsProps = {
  scale: number;
  onScaleChange(scale: number): void;
  animationActive: boolean;
  onAnimationActiveChange(active: boolean): void;
  animationMode: "sweep" | "oscillate";
  onAnimationModeChange(mode: "sweep" | "oscillate"): void;
};

const formatScale = (scale: number) =>
  Number.isFinite(scale) ? scale.toFixed(scale >= 100 ? 0 : scale >= 10 ? 1 : 2) : "—";

/** Exaggeration and playback of the deformed shape (#255); shown while that tool is on. */
export function DeformationControls({
  scale, onScaleChange, animationActive, onAnimationActiveChange, animationMode, onAnimationModeChange,
}: DeformationControlsProps) {
  const maxScale = Math.max(200, scale * 2);
  return (
    <div className="viewer-dock">
      <strong>Deformed shape</strong>
      <input
        type="range"
        aria-label="Exaggeration"
        min={0}
        max={maxScale}
        step={Math.max(0.01, maxScale / 20000)}
        value={scale}
        disabled={animationActive}
        onChange={(event) => onScaleChange(parseFloat(event.target.value))}
      />
      <span className="wb-num">{formatScale(scale)}×</span>
      <button type="button" onClick={() => onScaleChange(1)} title="True scale">1×</button>
      <button type="button" onClick={() => onAnimationActiveChange(!animationActive)}>{animationActive ? "Pause" : "Play"}</button>
      <select
        aria-label="Animation mode"
        value={animationMode}
        disabled={animationActive}
        onChange={(event) => onAnimationModeChange(event.target.value as "sweep" | "oscillate")}
      >
        <option value="sweep">Sweep 0→1→0</option>
        <option value="oscillate">Oscillate ±1</option>
      </select>
    </div>
  );
}
