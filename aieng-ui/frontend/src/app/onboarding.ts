// Onboarding + empty-state guidance (#395).
//
// The user drives modelling through a connected agent (Claude Code, Codex, …) in
// plain sentences; the UI's job is to make the very first action obvious. This module is the *pure* decision + copy
// layer so it can be unit-tested without rendering; OnboardingGuide.tsx renders it.

export interface OnboardingInputs {
  /** Are there any projects at all? */
  hasProjects: boolean;
  /** Does the selected project have a geometry/preview asset loaded? */
  hasViewerAsset: boolean;
  /** Name of the selected project, if one is selected. */
  selectedProjectName?: string | null;
  /** Status of the selected project. */
  status?: string | null;
}

export type OnboardingGuide =
  | { kind: "welcome" }
  | { kind: "empty-project"; projectName: string }
  /** An imported file gave no model; the faces stored for it are placeholders. */
  | { kind: "unreadable" }
  | { kind: "none" };

/**
 * Decide which guidance (if any) to show. Geometry present → never show; no
 * projects → first-run welcome; a selected project without
 * geometry → actionable empty-project guidance (always, it's transient + useful).
 */
export function resolveOnboarding(inputs: OnboardingInputs): OnboardingGuide {
  if (inputs.hasViewerAsset) return { kind: "none" };
  if (inputs.status === "preview_failed") return { kind: "unreadable" };
  const name = inputs.selectedProjectName?.trim();
  if (inputs.hasProjects && name) {
    return { kind: "empty-project", projectName: name };
  }
  return { kind: "welcome" };
}

/** Sentence that gets an empty project unblocked. */
export const EMPTY_PROJECT_PROMPT =
  "Build a CNC aluminium bracket, 80×60×8 mm, with 4 × M6 bolt holes";
