/**
 * @vitest-environment happy-dom
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { I18nProvider, translateText } from "../../i18n";
import { RuntimeSettingsDrawer } from "./RuntimeSettingsDrawer";

vi.mock("./LlmProviderSettings", () => ({ LlmProviderSettings: () => "Model key" }));

afterEach(cleanup);

const props = { open: true, runtime: null, runtimeDraft: null, runtimeNotice: null } as unknown as Parameters<typeof RuntimeSettingsDrawer>[0];

it("offers the language in the settings panel and remembers it", () => {
  render(<I18nProvider><RuntimeSettingsDrawer {...props} /></I18nProvider>);
  const choice = screen.getByDisplayValue("English");
  fireEvent.change(choice, { target: { value: "zh-CN" } });
  expect(document.documentElement.lang).toBe("zh-CN");
  expect(Object.values(window.localStorage)).toContain("zh-CN");
  fireEvent.change(choice, { target: { value: "en" } });
  expect(document.documentElement.lang).toBe("en");
});

it("shows the model key only to someone who stored one, and lets them remove it", () => {
  const view = render(<I18nProvider><RuntimeSettingsDrawer {...props} apiKey="" /></I18nProvider>);
  expect(screen.queryByText(/Model key/)).toBeNull();
  view.rerender(<I18nProvider><RuntimeSettingsDrawer {...props} apiKey="k" /></I18nProvider>);
  expect(screen.getByText(/Model key/)).toBeTruthy();
  view.rerender(<I18nProvider><RuntimeSettingsDrawer {...props} apiKey="" /></I18nProvider>);
  expect(screen.getByText(/Model key/)).toBeTruthy();
});

it("links to the public task form without setup or workbench context", () => {
  render(<I18nProvider><RuntimeSettingsDrawer {...props} /></I18nProvider>);
  const link = screen.getByRole("link", { name: /task on your own part .*public GitHub issue/i });
  expect(link.getAttribute("href")).toBe("https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml");
  expect(translateText(link.textContent ?? "", "zh-CN")).toMatch(/反馈.*公开.*GitHub/);
  expect(link.getAttribute("target")).toBe("_blank");
  expect(link.getAttribute("rel")?.split(/\s+/)).toContain("noreferrer");
});

it("shows a problem only when the preview runtime has one", () => {
  const runtime = (issues: string[]) => ({ probe: { issues } }) as unknown as typeof props.runtime;
  const view = render(<I18nProvider><RuntimeSettingsDrawer {...props} runtime={runtime([])} /></I18nProvider>);
  expect(screen.queryByText("Issues")).toBeNull();
  view.rerender(<I18nProvider><RuntimeSettingsDrawer {...props} runtime={runtime(["build123d import failed"])} /></I18nProvider>);
  expect(screen.getByText("build123d import failed")).toBeTruthy();
});
