import type { CurrentTargetItem, ProjectSummary } from "../types";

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
  missing_or_unknown: ["Not evaluated", "idle"],
  unverified: ["Unverified", "bad"],
};

export function staleResult(result: ResultSummary | null | undefined) {
  const status = result?.revalidation_status;
  if (result?.result_contract?.claim_tier === "stale_geometry" ||
      (status?.requires_revalidation && status.reason === "geometry_changed")) {
    return { label: "Outdated: model changed", warning: "Solved before the last model change. Solve again for this shape." };
  }
  if (!status?.requires_revalidation) return;
  return status.reason === "setup_changed"
    ? { label: "Setup changed", warning: "Historical results. The analysis setup changed. Solve again for this setup." }
    : { label: "Needs revalidation", warning: "Historical results. Revalidate before use." };
}

/**
 * "Did it solve", "can the number be trusted" and "does the design pass" are
 * three questions with three backend fields. This only words those fields; an
 * absent field reads as not evaluated and never as a pass.
 */
export function resolveVerdicts(result: ResultSummary | null | undefined): Verdict[] {
  const contract = result?.result_contract;
  const stale = staleResult(result);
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

  const acceptance = compareTargets(result);
  if (stale) {
    if (runs.length) {
      solve.value = "Past solve";
      solve.tone = "warn";
    }
    credibility.value = stale.label;
    credibility.tone = "bad";
    acceptance.detail = [stale.warning];
    if (result?.current_target_comparison !== undefined) {
      acceptance.detail.push("Recheck the current loads and supports before solving again.");
    }
    if (result?.current_target_comparison === undefined && result?.design_target_comparisons?.summary) {
      acceptance.detail.unshift(`Archived checks: ${acceptance.value}.`);
    }
    acceptance.value = "Solve again to know";
    acceptance.tone = "idle";
  }
  return [solve, credibility, acceptance];
}

function compareTargets(result: ResultSummary | null | undefined): Verdict {
  const verdict = (value: string, tone: VerdictTone, ...detail: string[]): Verdict =>
    ({ key: "acceptance", question: "Does it pass?", value, tone, detail });
  const current = result?.current_target_comparison;
  const legacy = current === undefined;
  const summary = legacy ? result?.design_target_comparisons?.summary : current?.summary;
  const items = legacy ? result?.design_target_comparisons?.items : current?.items;
  const conflicts = current?.items?.filter(item => item.reason_code === "load_intent_conflict");
  if (conflicts?.length) {
    const notes = conflicts.flatMap(item => item.notes ? [item.notes] : []);
    return verdict("On hold: load conflict", "warn", "Current checks", ...new Set(notes));
  }
  const noTargets = verdict("No targets set", "idle", "Record a limit such as a safety factor or maximum displacement to get a pass or fail.");
  if (!summary && legacy) return noTargets;
  const unavailable = verdict("Not evaluated", "warn", "Current acceptance cannot be verified from the recorded checks.");
  if (!summary) return unavailable;
  const { total, pass, fail, unknown = 0, not_evaluated = 0 } = summary;
  const undecided = unknown + not_evaluated;
  if (total == null || pass == null || fail == null ||
      ![total, pass, fail, unknown, not_evaluated].every(n => Number.isSafeInteger(n) && n >= 0) ||
      pass + fail + undecided !== total) return unavailable;
  if (!legacy && (!items || summary.unknown == null || summary.not_evaluated == null)) return unavailable;
  if (items && (items.length !== total ||
      items.filter(item => item.status === "pass").length !== pass ||
      items.filter(item => item.status === "fail").length !== fail)) return unavailable;
  if (!total) return noTargets;
  const detail = current ? ["Current checks", ...current.items.map(targetDetail)] : ["Archived checks"];
  if (fail) return verdict(`${fail} of ${total} fail`, "bad", ...detail);
  if (undecided) return verdict(`${undecided} of ${total} unknown`, "warn", ...detail);
  return verdict(`${pass} of ${total} pass`, "ok", ...detail);
}

function targetDetail(item: CurrentTargetItem): string {
  const { actual, expected, evidence } = item;
  const name = evidence?.component ? `Peak |${evidence.component}| on loaded faces`
    : item.metric === "total_mass" ? "Mass" : item.target_label || item.metric || item.target_id;
  const parts = [`${name}: ${item.status.replace(/_/g, " ")}`];
  const unit = actual?.unit ? ` ${actual.unit}` : "";
  if (actual?.value != null) parts.push(`actual ${actual.value}${unit}`);
  if (expected?.threshold != null) {
    const operator = expected.comparator || item.comparator;
    parts.push(`limit ${operator ? operator + " " : ""}${expected.threshold}${unit}`);
  }
  const faces = evidence?.governing_face_ids;
  if (faces?.length) parts.push(`governing${faces.length > 1 ? " (tie)" : ""}: ${faces.join(", ")}`);
  if (evidence?.run_id) parts.push(`run ${evidence.run_id}`);
  if (item.reason_code && (item.status === "unknown" || item.status === "not_evaluated")) {
    parts.push(item.reason_code.replace(/_/g, " "));
  }
  return parts.join(" · ");
}
