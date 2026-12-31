// @vitest-environment happy-dom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api, type Conversion } from "../api";
import { translateText } from "../i18n";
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
  ["part.SLDPRT", ["STEP", "Flat pattern"]],
  ["part.prt.12", ["STEP", "Flat pattern"]],
  ["part.IGS", ["STEP", "Flat pattern"]],
  ["part.brep", ["STEP", "Flat pattern"]],
  ["vice.ZIP", ["STEP"]],
  ["job.inp", ["Abaqus", "Ansys", "Nastran", "CalculiX"]],
  ["job.bdf", ["Abaqus", "Ansys", "CalculiX"]],
])("offers only what %s can become", (name, targets) => {
  open(name);
  const group = screen.getByRole("group", { name: "Convert to" });
  expect([...group.querySelectorAll("button")].map((button) => button.textContent)).toEqual(targets);
});

it("explains a file that it cannot take", () => {
  open("machine.sldasm");
  expect(screen.getByRole("alert").textContent).toMatch(/into one ZIP file/);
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

it("tells where loads and supports act, in both languages", async () => {
  const lines = [
    "Held XYZ: 4 mesh sides; X=0, Y=0 to 20, Z=0 to 10; area approximately 200.",
    "Nodal force Z: 5 nodes; X=60, Y=0 to 20, Z=10; surface area not verifiable.",
    "Pressure (normal along Z): 1 mesh side; X=0 to 10, Y=0 to 10, Z=10; area approximately 100.",
    "Pressure (normal): 2 mesh sides; X=0 to 10, Y=0 to 10, Z=0 to 9; area approximately 134.5.",
    "Traction: 3 sides without a unique boundary face; area not verifiable.",
  ];
  answer({ download: "abc", surface_checks: lines });
  open("job.inp");
  fireEvent.click(screen.getByText("Nastran"));
  expect((await screen.findByText("Where loads and supports act")).closest("details")?.querySelectorAll("li").length).toBe(5);
  expect(lines.map((line) => translateText(line, "zh-CN"))).toEqual([
    "XYZ 向固定：4 个网格面，X=0, Y=0 to 20, Z=0 to 10，面积约 200。",
    "Z 向节点力：5 个节点，X=60, Y=0 to 20, Z=10，无法核对受力面积。",
    "压力（沿 Z 法向）：1 个网格面，X=0 to 10, Y=0 to 10, Z=10，面积约 100。",
    "压力（法向）：2 个网格面，X=0 to 10, Y=0 to 10, Z=0 to 9，面积约 134.5。",
    "面力：3 个面不在零件表面上，无法核对面积。",
  ]);
});

it.each([
  ["freecad", "The file was opened and checked in FreeCAD."],
  ["step", "The file was checked here. It has not been opened in another CAD program."],
] as const)("names what FreeCAD was given: %s", async (target, said) => {
  answer({ download: "abc", target });
  open("plate.step");
  fireEvent.click(screen.getByRole("button", { name: "FreeCAD" }));
  expect(await screen.findByText(said)).toBeTruthy();
  expect(screen.queryByText("Open in the workbench")).toBeNull();
});

it("redraws a flat pattern with the K factor of the workshop", async () => {
  const sheet = { thickness_mm: 2, size_mm: [35, 52.14], bends: 1, k_factor: 0.5, cut_length_mm: 303 };
  answer({ download: "abc", target: "flat", sheet });
  answer({ download: "def", target: "flat", sheet: { ...sheet, k_factor: 0.38 } });
  open("bracket.step");
  fireEvent.click(screen.getByRole("button", { name: "Flat pattern" }));
  expect(await screen.findByText("35 × 52.14")).toBeTruthy();
  const redraw = screen.getByRole<HTMLButtonElement>("button", { name: "Redraw" });
  expect(redraw.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("K factor of your workshop"), { target: { value: "0.38" } });
  fireEvent.click(redraw);
  await waitFor(() => expect(screen.getByRole("link", { name: "Download" }).getAttribute("href")).toContain("def"));
  expect(convert.mock.calls.map((call) => call[2])).toEqual([{}, { kFactor: 0.38 }]);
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
