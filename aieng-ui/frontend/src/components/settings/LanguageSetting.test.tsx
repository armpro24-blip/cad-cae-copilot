/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { I18nProvider } from "../../i18n";
import { RuntimeSettingsDrawer } from "./RuntimeSettingsDrawer";

vi.mock("./LlmProviderSettings", () => ({ LlmProviderSettings: () => null }));

it("offers the language in the settings panel and remembers it", () => {
  const props = { open: true, runtime: null, runtimeDraft: null, runtimeNotice: null } as unknown as Parameters<typeof RuntimeSettingsDrawer>[0];
  render(<I18nProvider><RuntimeSettingsDrawer {...props} /></I18nProvider>);
  const choice = screen.getByDisplayValue("English");
  fireEvent.change(choice, { target: { value: "zh-CN" } });
  expect(document.documentElement.lang).toBe("zh-CN");
  expect(Object.values(window.localStorage)).toContain("zh-CN");
  fireEvent.change(choice, { target: { value: "en" } });
  expect(document.documentElement.lang).toBe("en");
});
