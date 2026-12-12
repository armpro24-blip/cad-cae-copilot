/** @vitest-environment happy-dom */
import { useLayoutEffect } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { useMeshConvergenceReport } from "./useMeshConvergenceReport";

const report = { solved_count: 3, overall_verdict: "converged" };
type Args = Parameters<typeof useMeshConvergenceReport>[0];
type Models = ReturnType<typeof useMeshConvergenceReport>;

function response(data: unknown = { available: true, report }) {
  return new Response(JSON.stringify(data), { status: 200 });
}

function mockFetch() {
  const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => response());
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function deferredResponse() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  return { promise, resolve };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("loads the report only when the project/version changes", async () => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useMeshConvergenceReport, {
    initialProps: { selectedId: null, geometryVersion: "v1" } as Args,
  });
  expect(result.current.meshConvergenceReport).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
  rerender({ selectedId: "project-a", geometryVersion: "v1" });
  await waitFor(() => expect(result.current.meshConvergenceReport).toEqual(report));
  expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/project-a/mesh-convergence-report");
  rerender({ selectedId: "project-a", geometryVersion: "v1" });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const refresh = deferredResponse();
  fetchMock.mockImplementationOnce(() => refresh.promise);
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  expect(result.current.meshConvergenceReport).toEqual(report);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const refreshedReport = { ...report, solved_count: 4 };
  await act(async () => { refresh.resolve(response({ available: true, report: refreshedReport })); });
  await waitFor(() => expect(result.current.meshConvergenceReport).toEqual(refreshedReport));
});

it.each(["project-b", null])("never commits an old report after selecting %s", async (selectedId) => {
  const fetchMock = mockFetch();
  const committed: Models[] = [];
  const { result, rerender } = renderHook((args: Args) => {
    const models = useMeshConvergenceReport(args);
    useLayoutEffect(() => { committed.push(models); });
    return models;
  }, { initialProps: { selectedId: "project-a", geometryVersion: "v1" } as Args });
  await waitFor(() => expect(result.current.meshConvergenceReport).toEqual(report));
  const pending = deferredResponse();
  fetchMock.mockImplementationOnce(() => pending.promise);
  committed.length = 0;
  rerender({ selectedId, geometryVersion: "v1" });
  expect(committed.length).toBeGreaterThan(0);
  for (const models of committed) expect(models.meshConvergenceReport).toBeNull();
});

it.each(["network", "http", "json", "missing"])("clears a previous report on %s refresh failure", async (failure) => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useMeshConvergenceReport, {
    initialProps: { selectedId: "project-a", geometryVersion: "v1" },
  });
  await waitFor(() => expect(result.current.meshConvergenceReport).toEqual(report));
  fetchMock.mockImplementationOnce(async () => {
    if (failure === "network") throw new Error("offline");
    if (failure === "missing") return response({ available: false });
    return failure === "http"
      ? new Response("unavailable", { status: 503 })
      : new Response("{not JSON", { status: 200 });
  });
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  await waitFor(() => expect(result.current.meshConvergenceReport).toBeNull());
});

it.each([
  ["project", "success"], ["project", "failure"],
  ["version", "success"], ["version", "failure"],
])("ignores a superseded %s request's late %s", async (scope, outcome) => {
  const fetchMock = mockFetch();
  const old = deferredResponse();
  const current = deferredResponse();
  fetchMock.mockImplementationOnce(() => old.promise).mockImplementationOnce(() => current.promise);
  const { result, rerender } = renderHook(useMeshConvergenceReport, {
    initialProps: { selectedId: "project-a", geometryVersion: "v1" },
  });
  rerender({ selectedId: scope === "project" ? "project-b" : "project-a", geometryVersion: "v2" });
  expect(fetchMock.mock.calls[0][1]?.signal?.aborted).toBe(true);
  await act(async () => { current.resolve(response()); });
  await waitFor(() => expect(result.current.meshConvergenceReport).toEqual(report));
  await act(async () => {
    old.resolve(outcome === "success" ? response({ available: false }) : new Response("old failure", { status: 503 }));
  });
  expect(result.current.meshConvergenceReport).toEqual(report);
});
