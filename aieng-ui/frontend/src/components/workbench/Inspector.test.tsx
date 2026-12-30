/** @vitest-environment happy-dom */
import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { Inspector } from "./Inspector";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function inspector(id: string, selected = true) {
  type App = React.ComponentProps<typeof Inspector>["app"];
  const app: Partial<App> = {
    selectedId: id,
    selectedProject: { id, name: id, status: "ready", created_at: "v0", updated_at: "v1" },
    selection: selected ? [{ pointer: "@face:f", label: "bore", surface_type: "cylinder", roles: [] }] : [],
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

it.each([
  ["selection", "Only the selection"],
  ["adjacent", "Selection, plus parts that must follow"],
])("protects the %s draft when its last target disappears", async (scope, label) => {
  const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new Error("denied")).mockResolvedValue();
  const view = render(inspector("hanger"));
  const copy = () => view.getByRole("button", { name: "Copy task for agent" }) as HTMLButtonElement;
  const choose = (value: string) => fireEvent.change(view.getByLabelText("May change"), { target: { value } });
  const blocked = () => {
    expect(view.getByDisplayValue("Inspect bore")).toBeTruthy();
    expect(view.queryByText("What the agent receives")).toBeNull();
    expect(view.queryByText("Copy the text below manually.")).toBeNull();
    expect(copy().disabled).toBe(true);
    copy().click();
    expect(write).toHaveBeenCalledTimes(1);
  };
  choose(scope);
  fireEvent.change(view.getByLabelText("Goal"), { target: { value: "Inspect bore" } });
  fireEvent.click(copy());
  await view.findByText("Copy the text below manually.");
  expect(write.mock.calls[0][0]).toContain(`Scope for authorized edits: ${label}.`);
  view.rerender(inspector("hanger", false));
  blocked();
  fireEvent.click(view.getByRole("tab", { name: "Checks" }));
  view.rerender(inspector("hanger"));
  view.rerender(inspector("hanger", false));
  fireEvent.click(view.getByRole("tab", { name: "Task" }));
  blocked();
  view.rerender(inspector("hanger"));
  fireEvent.click(copy());
  await view.findByText(/^Copied\./);
  expect(write.mock.calls[1][0]).toBe(write.mock.calls[0][0]);
  view.rerender(inspector("hanger", false));
  choose("model");
  fireEvent.click(copy());
  await view.findByText(/^Copied\./);
  expect(write.mock.calls[2][0]).toContain("Scope for authorized edits: Anything in the model.");
});

it("allows fresh model tasks after clearing a local goal or switching projects", async () => {
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const view = render(inspector("hanger", false));
  const goal = (value: string) => fireEvent.change(view.getByLabelText("Goal"), { target: { value } });
  const checkModel = async (value: string) => {
    goal(value);
    fireEvent.click(view.getByRole("button", { name: "Copy task for agent" }));
    await view.findByText(/^Copied\./);
    expect(write).toHaveBeenLastCalledWith(expect.stringContaining("Selected objects: none; whole model."));
  };
  const loseTarget = () => {
    view.rerender(inspector("hanger"));
    view.rerender(inspector("hanger", false));
    expect(view.queryByText("What the agent receives")).toBeNull();
  };
  await checkModel("Inspect model");
  loseTarget();
  goal(" ");
  await checkModel("Another task");
  loseTarget();
  view.rerender(inspector("plate", false));
  await checkModel("Inspect plate");
});
