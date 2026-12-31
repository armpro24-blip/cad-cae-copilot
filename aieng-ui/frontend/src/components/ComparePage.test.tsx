// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api, type Comparison } from "../api";
import { asText } from "../app/comparison";
import { ComparePage } from "./ComparePage";

const compare = vi.spyOn(api, "compareFiles");
const file = (name: string, lastModified = 0) => new File([name], name, { lastModified });
const part = { size_mm: [120, 80, 8], volume_mm3: 1000, solids: 1, faces: 20, same_faces: 16 };
const change = (text: string, count = 1) => ({ kind: "hole_added", values: [1], text, count, new: "", gone: "" });
const done = (over: Partial<Comparison> = {}): Comparison =>
  ({ status: "completed", changes: [], same: "", edges: "", kept: 1, tolerance_mm: 0.001, old: part, new: part, ...over });

function show(handed: File[] = [file("a.step"), file("b.step")]) {
  window.location.hash = "#compare";
  render(<ComparePage handed={handed} onClosed={vi.fn()} />);
}

beforeEach(() => { compare.mockResolvedValue(done()); });
afterEach(() => { cleanup(); vi.clearAllMocks(); window.location.hash = ""; });

it("compares as soon as both files are there, the older one first", async () => {
  show([]);
  expect(compare).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("New file"), { target: { files: [file("rev2.step", 200), file("rev1.step", 100)] } });
  expect(await screen.findByText("No difference in shape")).toBeTruthy();
  expect(compare.mock.calls[0].slice(0, 2).map((f) => (f as File).name)).toEqual(["rev1.step", "rev2.step"]);
  fireEvent.click(screen.getByRole("button", { name: "Swap old and new" }));
  await screen.findByText("No difference in shape");
  expect(compare.mock.calls[1].slice(0, 2).map((f) => (f as File).name)).toEqual(["rev2.step", "rev1.step"]);
});

it("lists the changes with their number and the figures that differ", async () => {
  compare.mockResolvedValue(done({ changes: [change("Hole Ø 6.6 → 8 mm", 4), change("Flat face 5 mm further out")], overall: ["Volume −1 %"] }));
  show();
  expect(await screen.findByText("Hole Ø 6.6 → 8 mm")).toBeTruthy();
  expect(screen.getByText("4×")).toBeTruthy();
  expect(screen.getByText("Volume −1 %")).toBeTruthy();
  expect(screen.queryByText("No difference in shape")).toBeNull();
  const row = screen.getByRole("button", { name: "Flat face 5 mm further out" });
  fireEvent.click(row);
  expect(row.getAttribute("aria-pressed")).toBe("true");
});

it("does not call files equal when the comparison may have missed something", async () => {
  const cautions = ["The volumes differ, but no changed surface was found. Compare the two files in your CAD program."];
  compare.mockResolvedValue(done({ unexplained: true, cautions }));
  expect(asText(done({ unexplained: true }), ["a", "b"])).not.toContain("No difference");
  expect(asText(done(), ["a", "b"])).toContain("No difference");
  show();
  expect(await screen.findByText(/no changed surface was found/)).toBeTruthy();
  expect(screen.queryByText("No difference in shape")).toBeNull();
});

it("shows a long list in two steps", async () => {
  compare.mockResolvedValue(done({ changes: Array.from({ length: 15 }, (_, i) => change(`New hole Ø ${i + 1} mm`)) }));
  show();
  fireEvent.click(await screen.findByText("Show 3 more"));
  expect(screen.getByText("New hole Ø 15 mm")).toBeTruthy();
});

it("names the file that could not be read, and tries again once cadmpeg is there", async () => {
  compare.mockResolvedValueOnce({ status: "error", code: "not_step", side: "new", message: "This is not a readable STEP file." });
  show();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("b.step");
  expect(alert.textContent).toContain("not a readable STEP file");
  cleanup();
  compare.mockResolvedValueOnce({ status: "error", code: "cadmpeg_missing", side: "old", version: "1", url: "https://x.test/", folder: "C:/p" });
  show([file("a.sldprt"), file("b.sldprt")]);
  const again = await screen.findByRole("button", { name: "Try again" });
  await act(async () => { fireEvent.click(again); });
  expect(await screen.findByText("No difference in shape")).toBeTruthy();
});

it("opens on a comparison that an agent made, and starts a new one from there", async () => {
  const stored = vi.spyOn(api, "storedComparison").mockResolvedValue(done({ names: ["rev_a.step", "rev_b.step"], changes: [change("New hole Ø 5 mm")] }));
  window.location.hash = "#compare=0123";
  render(<ComparePage handed={[]} onClosed={vi.fn()} />);
  expect(await screen.findByText("New hole Ø 5 mm")).toBeTruthy();
  expect(stored.mock.calls[0][0]).toBe("0123");
  expect(screen.getByText("rev_a.step")).toBeTruthy();
  expect(compare).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("New file"), { target: { files: [file("b.step", 2), file("a.step", 1)] } });
  expect(await screen.findByText("No difference in shape")).toBeTruthy();
  expect(screen.queryByText("rev_a.step")).toBeNull();
});

it("says so when the linked comparison is gone", async () => {
  vi.spyOn(api, "storedComparison").mockRejectedValue(new Error("This comparison is no longer stored. Compare the files again."));
  window.location.hash = "#compare=0123";
  render(<ComparePage handed={[]} onClosed={vi.fn()} />);
  expect((await screen.findByRole("alert")).textContent).toContain("no longer stored");
});
