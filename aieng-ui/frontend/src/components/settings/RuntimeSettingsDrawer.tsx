import { useState } from "react";

import type { Notice } from "../../appTypes";
import type { LLMConfig, RuntimeConfig, RuntimeConfigSnapshot } from "../../types";
import { ActionIcon } from "../common";
import { LanguageSetting } from "./LanguageSetting";
import { LlmProviderSettings } from "./LlmProviderSettings";
import { SettingsSection } from "./SettingsSection";

type RuntimeSettingsDrawerProps = {
  open: boolean;
  runtime: RuntimeConfigSnapshot | null;
  runtimeDraft: RuntimeConfig | null;
  runtimeBusy: boolean;
  runtimeNotice: Notice | null;
  runtimeProvider: string;
  runtimeReady: boolean;
  llmConfig: LLMConfig;
  llmReady: boolean;
  apiKey: string;
  onApiKeyChange(key: string): void;
  onClose(): void;
  onDraftChange<K extends keyof RuntimeConfig>(key: K, value: RuntimeConfig[K]): void;
  onLlmChange<K extends keyof LLMConfig>(key: K, value: LLMConfig[K]): void;
  onLlmPreset(provider: string): void;
  onLlmRestore(): void;
  onLlmTestResult?(status: "config_ok" | "conn_ok" | "error", message: string): void;
  onTest(): void;
  onSave(): void;
  onRestore(): void;
};

function PreviewAdapterSection({
  runtimeDraft,
  runtimeBusy,
  runtime,
  runtimeProvider,
  runtimeReady,
  onDraftChange,
  onTest,
  onSave,
  onRestore,
}: {
  runtimeDraft: RuntimeConfig | null;
  runtimeBusy: boolean;
  runtime: RuntimeConfigSnapshot | null;
  runtimeProvider: string;
  runtimeReady: boolean;
  onDraftChange<K extends keyof RuntimeConfig>(key: K, value: RuntimeConfig[K]): void;
  onTest(): void;
  onSave(): void;
  onRestore(): void;
}) {
  return (
    <SettingsSection
      title="Preview"
      status={runtimeReady ? "Ready" : "Needs config"}
      about="Previews are built with build123d/OCP."
    >
      <div className="runtime-config-grid">
        <label className="form-field">
          <span>Topology backend</span>
          <select
            value={runtimeDraft?.topology_backend ?? "auto"}
            disabled={runtimeBusy}
            onChange={(event) => onDraftChange("topology_backend", event.target.value)}
          >
            <option value="auto">auto</option>
            <option value="mock">mock</option>
            <option value="occ">occ</option>
          </select>
        </label>
        <label className="form-field runtime-config-span">
          <span>AIENG_ROOT</span>
          <input
            value={runtimeDraft?.aieng_root ?? ""}
            disabled={runtimeBusy}
            onChange={(event) => onDraftChange("aieng_root", event.target.value)}
            placeholder="aieng repository directory"
          />
        </label>
      </div>

      <div className="action-row runtime-config-actions">
        <button disabled={!runtimeDraft || runtimeBusy} onClick={onTest}>
          <ActionIcon name="test" />
          Test
        </button>
        <button disabled={!runtimeDraft || runtimeBusy} onClick={onSave}>
          <ActionIcon name="save" />
          Save
        </button>
        <button disabled={!runtime?.defaults || runtimeBusy} onClick={onRestore}>
          <ActionIcon name="restore" />
          Reset
        </button>
      </div>

      <div className="runtime-probe-grid">
        <div>
          <span>Provider</span>
          <strong>{runtimeProvider}</strong>
        </div>
        <div>
          <span>Status</span>
          <strong>{runtimeReady ? "Ready" : "Needs config"}</strong>
        </div>
        <div>
          <span>Topology</span>
          <strong>{runtime?.probe.topology_backend_resolved ?? "-"}</strong>
        </div>
        <div>
          <span>build123d</span>
          <strong>{runtimeReady ? "Available" : "Not found"}</strong>
        </div>
      </div>
    </SettingsSection>
  );
}

export function RuntimeSettingsDrawer({
  open,
  runtime,
  runtimeDraft,
  runtimeBusy,
  runtimeNotice,
  runtimeProvider,
  runtimeReady,
  llmConfig,
  llmReady,
  apiKey,
  onApiKeyChange,
  onClose,
  onDraftChange,
  onLlmChange,
  onLlmPreset,
  onLlmRestore,
  onLlmTestResult,
  onTest,
  onSave,
  onRestore,
}: RuntimeSettingsDrawerProps) {
  // Only for someone who stored a key earlier: the connected agent needs none.
  const [keyStored, setKeyStored] = useState(false);
  if (apiKey && !keyStored) setKeyStored(true);
  if (!open) return null;

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="settings-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Environment settings"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="drawer-header">
          <div>
            <h2>Settings</h2>
          </div>
          <button type="button" className="ghost-button drawer-close" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="drawer-body">
          <LanguageSetting />

          {keyStored && <LlmProviderSettings
            llmConfig={llmConfig}
            llmReady={llmReady}
            apiKey={apiKey}
            onChange={onLlmChange}
            onApiKeyChange={onApiKeyChange}
            onPreset={onLlmPreset}
            onRestore={onLlmRestore}
            onTestResult={onLlmTestResult}
          />}

          <PreviewAdapterSection
            runtimeDraft={runtimeDraft}
            runtimeBusy={runtimeBusy}
            runtime={runtime}
            runtimeProvider={runtimeProvider}
            runtimeReady={runtimeReady}
            onDraftChange={onDraftChange}
            onTest={onTest}
            onSave={onSave}
            onRestore={onRestore}
          />

          {runtime?.probe.issues?.length ? (
            <div className="summary-note">
              <strong>Issues</strong>
              <p>{runtime.probe.issues.join("; ")}</p>
            </div>
          ) : null}

          {runtime?.probe.bridge_error ? (
            <div className="summary-note">
              <strong>Bridge error</strong>
              <p>{runtime.probe.bridge_error}</p>
            </div>
          ) : null}

          {runtimeNotice ? (
            <div className={`result-banner result-${runtimeNotice.tone}`}>
              <strong>{runtimeNotice.title}</strong>
              <span>{runtimeNotice.detail}</span>
            </div>
          ) : null}

          <a
            className="summary-note"
            href="https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml"
            target="_blank"
            rel="noopener noreferrer"
          >
            Report a task on your own part (public GitHub issue)
          </a>
        </div>
      </aside>
    </div>
  );
}
