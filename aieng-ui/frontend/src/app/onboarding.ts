// Onboarding + empty-state guidance (#395).
//
// The workbench is a Read + Handoff surface: the user drives actions through a
// connected agent (Claude Code, Codex, …) via `/commands`, and the UI's job is to
// make the very first action obvious. This module is the *pure* decision + copy
// layer so it can be unit-tested without rendering; OnboardingGuide.tsx renders it.

export interface OnboardingInputs {
  /** Are there any projects at all? */
  hasProjects: boolean;
  /** Does the selected project have a geometry/preview asset loaded? */
  hasViewerAsset: boolean;
  /** Name of the selected project, if one is selected. */
  selectedProjectName?: string | null;
  /** Has the user dismissed the first-run welcome (persisted)? */
  welcomeDismissed: boolean;
}

export type OnboardingGuide =
  | { kind: "welcome" }
  | { kind: "empty-project"; projectName: string }
  | { kind: "none" };

/**
 * Decide which guidance (if any) to show. Geometry present → never show; no
 * projects → first-run welcome (until dismissed); a selected project without
 * geometry → actionable empty-project guidance (always, it's transient + useful).
 */
export function resolveOnboarding(inputs: OnboardingInputs): OnboardingGuide {
  if (inputs.hasViewerAsset) return { kind: "none" };
  const name = inputs.selectedProjectName?.trim();
  if (inputs.hasProjects && name) {
    return { kind: "empty-project", projectName: name };
  }
  if (!inputs.welcomeDismissed) return { kind: "welcome" };
  return { kind: "none" };
}

/** Command that gets an empty project unblocked. */
export const EMPTY_PROJECT_COMMAND =
  "/build a CNC aluminium bracket, 80×60×8 mm, with 4 × M6 bolt holes";
