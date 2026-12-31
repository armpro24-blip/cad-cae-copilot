// @vitest-environment happy-dom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api } from "../api";
import { useFileIntake } from "./useFileIntake";

const convert = vi.spyOn(api, "convertFile");
const step = new File(["s"], "gear.step");
vi.spyOn(api, "convertedStep").mockResolvedValue(step);

const app = { busy: false, setNotice: vi.fn(), runWorkbenchImportFlow: vi.fn(async () => {}) };
const start = (over = {}, enabled = true) =>
  renderHook(() => useFileIntake({ ...app, ...over }, { into: "p1", enabled })).result;

/** Drops a file on the window and says whether the browser was kept from opening it. */
async function drop(name: string) {
  const event = new Event("drop", { cancelable: true, bubbles: true });
  Object.assign(event, { dataTransfer: { types: ["Files"], files: [new File(["x"], name)] } });
  await act(async () => { window.dispatchEvent(event); });
  return event.defaultPrevented;
}

beforeEach(() => { window.location.hash = ""; });
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it("imports a dropped STEP file as it is", async () => {
  start();
  expect(await drop("part.STP")).toBe(true);
  expect(app.runWorkbenchImportFlow).toHaveBeenCalledWith(expect.objectContaining({ name: "part.STP" }), "p1");
  expect(convert).not.toHaveBeenCalled();
});

it("turns a native part into STEP on the way in and keeps the points to check at hand", async () => {
  const result = { status: "completed" as const, download: "abc", files: ["gear.step", "README.md"], warnings: ["one", "two"] };
  convert.mockResolvedValueOnce(result);
  const hook = start();
  await drop("gear.SLDPRT");
  await waitFor(() => expect(app.runWorkbenchImportFlow).toHaveBeenCalled());
  const [file, project, after] = app.runWorkbenchImportFlow.mock.calls[0] as unknown as [File, string, { detail: string; action: { run(): void } }];
  expect([file, project, after.detail]).toEqual([step, "p1", "2 points to check"]);
  act(() => after.action.run());
  expect(hook.current.handed?.result).toBe(result);
  expect(window.location.hash).toBe("#convert");
});

it("explains a part that could not be read and imports nothing", async () => {
  convert.mockResolvedValueOnce({ status: "error", code: "cadmpeg_missing" });
  const hook = start();
  await drop("gear.ipt");
  await waitFor(() => expect(hook.current.handed?.result?.code).toBe("cadmpeg_missing"));
  expect(app.runWorkbenchImportFlow).not.toHaveBeenCalled();
});

it("takes an analysis file to the conversion page", async () => {
  const hook = start();
  await drop("job.inp");
  expect(hook.current.handed?.file.name).toBe("job.inp");
  expect(window.location.hash).toBe("#convert");
});

it("keeps the page but takes no file while the workbench is busy", async () => {
  start({ busy: true });
  expect(await drop("part.step")).toBe(true);
  expect(app.runWorkbenchImportFlow).not.toHaveBeenCalled();
});

it("compares two parts that are dropped together and imports neither", async () => {
  const hook = start();
  const event = new Event("drop", { cancelable: true, bubbles: true });
  const files = [new File(["b"], "rev-b.step", { lastModified: 2 }), new File(["a"], "rev-a.SLDPRT", { lastModified: 1 })];
  Object.assign(event, { dataTransfer: { types: ["Files"], files } });
  await act(async () => { window.dispatchEvent(event); });
  expect(hook.current.compared.map((file) => file.name)).toEqual(["rev-a.SLDPRT", "rev-b.step"]);
  expect(window.location.hash).toBe("#compare");
  expect(app.runWorkbenchImportFlow).not.toHaveBeenCalled();
});
