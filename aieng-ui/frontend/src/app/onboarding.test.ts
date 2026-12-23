import { describe, expect, it } from "vitest";
import {
  EMPTY_PROJECT_PROMPT,
  resolveOnboarding,
} from "./onboarding";

describe("resolveOnboarding", () => {
  it("shows the welcome on an install with no projects", () => {
    expect(
      resolveOnboarding({ hasProjects: false, hasViewerAsset: false }),
    ).toEqual({ kind: "welcome" });
  });

  it("guides an empty (geometry-less) project", () => {
    expect(
      resolveOnboarding({
        hasProjects: true,
        hasViewerAsset: false,
        selectedProjectName: "Bracket A",
      }),
    ).toEqual({ kind: "empty-project", projectName: "Bracket A" });
  });

  it("says so when the imported file gave no model", () => {
    const failed = { hasProjects: true, selectedProjectName: "Bracket A", status: "preview_failed" };
    expect(resolveOnboarding({ ...failed, hasViewerAsset: false })).toEqual({ kind: "unreadable" });
    expect(resolveOnboarding({ ...failed, hasViewerAsset: true })).toEqual({ kind: "none" });
  });

  it("shows nothing once a geometry preview exists", () => {
    expect(
      resolveOnboarding({
        hasProjects: true,
        hasViewerAsset: true,
        selectedProjectName: "Bracket A",
      }),
    ).toEqual({ kind: "none" });
  });

  it("treats a blank/whitespace project name as no selection (falls back to welcome)", () => {
    expect(
      resolveOnboarding({
        hasProjects: true,
        hasViewerAsset: false,
        selectedProjectName: "   ",
      }),
    ).toEqual({ kind: "welcome" });
  });
});

it("suggests a plain sentence, not a removed slash command", () => {
  expect(EMPTY_PROJECT_PROMPT).toMatch(/^Build /);
});
