import type { ReactNode } from "react";

import { EMPTY_PROJECT_PROMPT, type OnboardingGuide as Guide } from "../app/onboarding";
import { CommandChip } from "./CommandChip";
import { ConnectAgentLink } from "./ConnectAgentLink";

type OnboardingGuideProps = {
  guide: Exclude<Guide, { kind: "none" }>;
  projectId: string | null;
  children: ReactNode;
};

/** The two ways to get a model into an empty workbench. */
export function OnboardingGuide({ guide, projectId, children }: OnboardingGuideProps) {
  return (
    <section className="wb-start">
      <h2>{guide.kind === "welcome" ? "Open a model to start" : "This project has no model yet"}</h2>
      {children}
      <p>Or ask your connected agent to build one:</p>
      <CommandChip command={projectId ? `${EMPTY_PROJECT_PROMPT}. Use project_id ${projectId}.` : EMPTY_PROJECT_PROMPT} />
      <ConnectAgentLink />
    </section>
  );
}
