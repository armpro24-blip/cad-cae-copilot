import type { ReactNode } from "react";
import { X } from "lucide-react";
import { CommandChip } from "./CommandChip";
import { EMPTY_PROJECT_COMMAND, type OnboardingGuide as Guide } from "../app/onboarding";

type OnboardingGuideProps = {
  guide: Exclude<Guide, { kind: "none" }>;
  onDismissWelcome(): void;
  children: ReactNode;
};

/** File selection is local. The example command only copies to the clipboard. */
export function OnboardingGuide({ guide, onDismissWelcome, children }: OnboardingGuideProps) {
  return (
    <section className="onboarding-bar">
      {children}
      <details>
        <summary>Build a part with your agent</summary>
        <p>Copy this example into your connected agent.</p>
        <CommandChip command={EMPTY_PROJECT_COMMAND} className="onboarding-cmd" />
      </details>
      {guide.kind === "welcome" && (
        <button type="button" className="sessions-icon-btn" title="Dismiss welcome" onClick={onDismissWelcome}>
          <X size={16} aria-hidden />
        </button>
      )}
    </section>
  );
}
