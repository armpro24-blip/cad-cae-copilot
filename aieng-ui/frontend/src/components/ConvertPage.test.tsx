// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api, type Conversion } from "../api";
import { ConvertPage } from "./ConvertPage";

const convert = vi.spyOn(api, "convertFile");
const answer = (value: Partial<Conversion>) => convert.mockResolvedValueOnce({ status: "completed", ...value });

function open(name: string) {
  render(<ConvertPage handed={null} onClosed={() => {}} onOpen={() => {}} />);
  fireEvent.change(screen.getByLabelText("File to convert"), { target: { files: [new File(["x"], name)] } });
}

beforeEach(() => { window.location.hash = "#convert"; });
afterEach(() => { cleanup(); convert.mockReset(); });

it("stays closed until its address is opened", async () => {
  window.location.hash = "";
  render(<ConvertPage handed={null} onClosed={() => {}} onOpen={() => {}} />);
  expect(screen.queryByRole("dialog")).toBeNull();
  window.location.hash = "#convert";
  fireEvent(window, new Event("hashchange"));
  expect(await screen.findByText("Convert a file for other software")).toBeTruthy();
});

it.each([
  ["part.SLDPRT", ["STEP"]],
  ["part.prt.12", ["STEP"]],
  ["job.inp", ["Abaqus", "Ansys", "Nastran", "CalculiX"]],
  ["job.bdf", ["Abaqus", "Ansys", "CalculiX"]],
])("offers only what %s can become", (name, targets) => {
  open(name);
  const group = screen.getByRole("group", { name: "Convert to" });
  expect([...group.querySelectorAll("button")].map((button) => button.textContent)).toEqual(targets);
});

it("explains a file that it cannot take", () => {
  open("machine.sldasm");
  expect(screen.getByRole("alert").textContent).toMatch(/Assemblies are not read/);
  expect(screen.queryByRole("group")).toBeNull();
});

it("keeps the chosen load case when content is left out", async () => {
  answer({ status: "needs_user_input", code: "choose_case", cases: [{ id: 1, title: "PULL" }, { id: 2, title: "" }] });
  answer({ status: "needs_user_input", code: "not_read", not_read: ["temperatures"], file_case: 1 });
  answer({ download: "abc", checks: [{ check: "nodes", value: 8 }, { check: "gravity", value: [0, 0, 0] }], not_read: ["temperatures"] });
  open("job.inp");
  fireEvent.click(screen.getByText("Nastran"));
  fireEvent.click(await screen.findByText("1: PULL"));
  fireEvent.click(await screen.findByText("Leave them out and convert"));
  const link = await screen.findByRole("link", { name: "Download" });
  expect(link.getAttribute("href")).toContain("/api/conversions/abc.zip");
  expect(convert.mock.calls.map((call) => call[2])).toEqual([{}, { fileCase: 1 }, { fileCase: 1, accepted: ["temperatures"] }]);
  expect(screen.getByText("Nodes")).toBeTruthy();
  expect(screen.queryByText("Gravity")).toBeNull();
});

it("drops the answer for a file that was replaced", async () => {
  let finish = (_: Conversion) => {};
  convert.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  open("old.inp");
  fireEvent.click(screen.getByText("Ansys"));
  fireEvent.change(screen.getByLabelText("File to convert"), { target: { files: [new File(["x"], "new.inp")] } });
  finish({ status: "completed", download: "old" });
  await waitFor(() => expect(screen.queryByText("Converting and checking…")).toBeNull());
  expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
});

it("says why nothing was delivered", async () => {
  answer({ status: "error", code: "not_usable", problems: ["The file holds no closed solid."] });
  open("part.ipt");
  fireEvent.click(screen.getByText("STEP"));
  expect(await screen.findByText("The file holds no closed solid.")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
});

it("shows an answer that was reached elsewhere and opens its STEP file", () => {
  const file = new File(["x"], "gear.sldprt");
  const result: Conversion = { status: "completed", download: "abc", warnings: ["A solid has no volume."] };
  const onOpen = vi.fn();
  const onClosed = vi.fn();
  render(<ConvertPage handed={{ file, result }} onClosed={onClosed} onOpen={onOpen} />);
  expect(screen.getByText("A solid has no volume.")).toBeTruthy();
  fireEvent.click(screen.getByText("Open in the workbench"));
  expect(onOpen).toHaveBeenCalledWith(file, result);
  expect(onClosed).toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).toBeNull();
});
