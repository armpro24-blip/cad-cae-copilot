import type { ProjectSummary } from "../types";

export type VerdictTone = "ok" | "warn" | "bad" | "idle";
export type Verdict = {
  key: "solve" | "credibility" | "acceptance";
  /** The question this verdict answers. */
  question: string;
  value: string;
  tone: VerdictTone;
  detail: string[];
};

type ResultSummary = NonNullable<NonNullable<ProjectSummary["cae"]>["result_summary"]>;

const TIERS: Record<string, [string, VerdictTone]> = {
  executed_solver_result: ["Solver result", "ok"],
  proxy_assembly_result: ["Simplified assembly", "warn"],
  surrogate_prediction: ["Prediction only", "warn"],
  critique_finding: ["Rule check only", "warn"],
  imported_computed_metrics: ["Imported numbers", "warn"],
  unreliable_mesh: ["Mesh too coarse", "bad"],
  stale_geometry: ["Outdated: model changed", "bad"],
  missing_or_unknown: ["Not evaluated", "idle"],
  unverified: ["Unverified", "bad"],
};

/**
 * "Did it solve", "can the number be trusted" and "does the design pass" are
 * three questions with three backend fields. This only words those fields; an
 * absent field reads as not evaluated and never as a pass.
 */
export function resolveVerdicts(result: ResultSummary | null | undefined): Verdict[] {
  const contract = result?.result_contract;
  const runs = contract?.completed_solver_run_ids ?? [];
  const solve: Verdict = {
    key: "solve",
    question: "Did it solve?",
    value: runs.length ? "Solved" : result?.status.has_results ? "No run recorded" : "Not run",
    tone: runs.length ? "ok" : result?.status.has_results ? "warn" : "idle",
    detail: runs.length ? [`Completed: ${runs.join(", ")}`] : [],
  };

  const qualifications = contract?.qualifications ?? [];
  const [tierLabel, tierTone] = contract
    ? TIERS[contract.claim_tier] ?? [contract.claim_tier.replace(/_/g, " "), "warn" as const]
    : ["Not evaluated", "idle" as const];
  const qualified = tierTone === "ok" && qualifications.length > 0;
  const credibility: Verdict = {
    key: "credibility",
    question: "Can it be trusted?",
    value: qualified ? "With reservations" : tierLabel,
    tone: qualified ? "warn" : tierTone,
    detail: contract ? [contract.reason, ...qualifications].filter((line): line is string => Boolean(line)) : [],
  };

  const targets = result?.design_target_comparisons?.summary;
  const total = targets?.total ?? 0;
  const undecided = (targets?.unknown ?? 0) + (targets?.not_evaluated ?? 0);
  const compared = !total
    ? "No targets set"
    : targets!.fail
      ? `${targets!.fail} of ${total} fail`
      : undecided
        ? `${undecided} of ${total} unknown`
        : `${total} of ${total} pass`;
  // The comparison describes the shape that was solved, not the one on screen.
  const outdated = total > 0 && contract?.claim_tier === "stale_geometry";
  const acceptance: Verdict = {
    key: "acceptance",
    question: "Does it pass?",
    value: outdated ? "Solve again to know" : compared,
    tone: !total || outdated ? "idle" : targets!.fail ? "bad" : undecided ? "warn" : "ok",
    detail: outdated ? [`Before the model changed: ${compared}.`] : total ? [] : ["Record a limit such as a safety factor or maximum displacement to get a pass or fail."],
  };
  return [solve, credibility, acceptance];
}
