import type { CadGenerationProgress } from "../appTypes";

/** One line over the model while a build runs. The Activity list holds the code, times and errors. */
export function CadProgressPanel({ progress }: { progress: CadGenerationProgress }) {
  const stage = progress.stages.find((item) => item.id === progress.activeStage);
  if (progress.fatalError) return <div className="viewer-cad-progress is-failed" role="alert">Build failed. Activity shows why.</div>;
  if (!stage) return null;
  return (
    <div className="viewer-cad-progress" role="status">
      <i className="wb-dot is-running" aria-hidden />
      <span>{stage.label}</span>
      {typeof stage.elapsedS === "number" && <small>{stage.elapsedS} s</small>}
    </div>
  );
}
