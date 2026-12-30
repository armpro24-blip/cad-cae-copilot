/** @vitest-environment happy-dom */
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { Inspector } from "./Inspector";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function inspector(id: string) {
  type App = React.ComponentProps<typeof Inspector>["app"];
  const app: Partial<App> = {
    selectedId: id,
    selectedProject: { id, name: id, status: "ready", created_at: "v0", updated_at: "v1" },
    selection: [{ pointer: "@face:f", label: "bore", surface_type: "cylinder", roles: [] }],
    caeSetupReady: true,
  };
  return <Inspector app={app as App} outlineShown={false} onOutline={vi.fn()} />;
}

it("keeps the copied task limits across tabs but resets the draft on each project switch", async () => {
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const view = render(inspector("hanger"));
  const keep = () => view.getByLabelText("Keep loads, supports and material") as HTMLInputElement;
  const copy = async () => {
    fireEvent.click(view.getByRole("button", { name: "Copy task for agent" }));
    await view.findByText(/^Copied\./);
  };
  fireEvent.change(view.getByLabelText("Goal"), { target: { value: "Inspect bore" } });
  fireEvent.change(view.getByLabelText("May change"), { target: { value: "selection" } });
  fireEvent.click(keep());
  await copy();
  const text = write.mock.calls[0][0];
  expect(text).toContain("Goal: Inspect bore");
  expect(text).toContain("Project: hanger (project_id: hanger)");
  expect(text).toContain("@face:f");
  expect(text).toContain("Scope for authorized edits: Only the selection.");
  expect(text).not.toContain("Keep the loads");

  fireEvent.click(view.getByRole("tab", { name: "Checks" }));
  fireEvent.click(view.getByRole("tab", { name: "Task" }));
  expect(view.queryByText(/^Copied\./)).toBeNull();
  await copy();
  expect(write.mock.calls[1][0]).toBe(text);
  expect(keep().checked).toBe(false);

  for (const id of ["plate", "hanger"]) {
    view.rerender(inspector(id));
    expect((view.getByLabelText("Goal") as HTMLTextAreaElement).value).toBe("");
    expect((view.getByLabelText("May change") as HTMLSelectElement).value).toBe("adjacent");
    expect(keep().checked).toBe(true);
  }
});
