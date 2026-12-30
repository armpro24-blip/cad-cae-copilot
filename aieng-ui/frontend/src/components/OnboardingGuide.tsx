import type { ReactNode } from "react";

import { EMPTY_PROJECT_PROMPT, type OnboardingGuide as Guide } from "../app/onboarding";
import { translateText } from "../i18n";
import { CommandChip } from "./CommandChip";
import { ConnectAgentLink } from "./ConnectAgentLink";

type OnboardingGuideProps = {
  guide: Exclude<Guide, { kind: "none" }>;
  projectId: string | null;
  importing: boolean;
  children: ReactNode;
};

const TITLES = {
  welcome: "Open a model to start",
  "empty-project": "This project has no model yet",
  unreadable: "No model could be read from this file",
};

/** The two ways to get a model into an empty workbench. */
export function OnboardingGuide({ guide, projectId, importing, children }: OnboardingGuideProps) {
  if (importing) {
    return <section className="wb-start" role="status"><h2>Importing…</h2></section>;
  }
  const prompt = translateText(EMPTY_PROJECT_PROMPT);
  return (
    <section className="wb-start">
      <h2>{TITLES[guide.kind]}</h2>
      {guide.kind === "unreadable" && <p>Export it again from your CAD program as STEP with solid bodies, then choose the new file.</p>}
      {children}
      <p>Or ask your connected agent to build one:</p>
      <CommandChip command={projectId ? `${prompt} (project_id: ${projectId})` : prompt} />
      <ConnectAgentLink />
    </section>
  );
}
