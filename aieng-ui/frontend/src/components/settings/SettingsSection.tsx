import type { ReactNode } from "react";

/** One setting group, folded to its name and state until someone needs it. */
export function SettingsSection({ title, status, about, children }: {
  title: string;
  status: string;
  about: string;
  children: ReactNode;
}) {
  return (
    <details className="settings-section">
      <summary>
        <h3>{title}</h3>
        <span>{status}</span>
      </summary>
      <p className="summary-note">{about}</p>
      {children}
    </details>
  );
}
