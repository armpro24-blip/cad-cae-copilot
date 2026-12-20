/** @vitest-environment happy-dom */
import { useLayoutEffect } from "react";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { shapeOptimizationStudy } from "./optimizationStudy";
import * as convergenceProjection from "./optimizationConvergence";
import { useOptimizationStudy } from "./useOptimizationStudy";

const ranking = {
  candidates: [{ candidate_id: "c1", rank: 1, feasibility: "feasible", metrics: { mass: 2 } }],
  safe_to_accept: false,
  baseline_modified: false,
};
const recommendation = { headline: "Advisory only", caveats: ["Check buckling"] };
const report = { summary: "One candidate", candidate_count: 1 };
const convergence = { iterations: [{ index: 1, incumbent_objective: 2, feasible: true }] };
const artifacts = {
  ranking: { report: ranking },
  recommendation: { report: recommendation },
  report: { report },
  convergence: { report: convergence },
};
const summary = { artifacts };
const emptyModels = {
  editComparison: null,
  optimizationStudy: null,
  optimizationConvergence: null,
};
const fullModels = {
  editComparison: null,
  optimizationStudy: shapeOptimizationStudy(ranking, recommendation, report),
  optimizationConvergence: convergenceProjection.shapeOptimizationConvergence(convergence),
};
type Args = Parameters<typeof useOptimizationStudy>[0];

function response(data: unknown = summary) {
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
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("loads both projections with one request per project/version", async () => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useOptimizationStudy, {
    initialProps: { selectedId: null, geometryVersion: "v1" } as Args,
  });
  expect(result.current).toEqual(emptyModels);
  expect(fetchMock).not.toHaveBeenCalled();

  rerender({ selectedId: "project-a", geometryVersion: "v1" });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/project-a/design-study/summary");

  rerender({ selectedId: "project-a", geometryVersion: "v1" });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(result.current).toEqual(fullModels));

  rerender({ selectedId: null, geometryVersion: null });
  expect(result.current).toEqual(emptyModels);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it.each([null, {}, { artifacts: {} }, { artifacts: { convergence: { report: { iterations: [] } } } }])(
  "clears previous models for an empty summary: %j",
  async (empty) => {
    const fetchMock = mockFetch();
    const { result, rerender } = renderHook(useOptimizationStudy, {
      initialProps: { selectedId: "project-a", geometryVersion: "v1" },
    });
    await waitFor(() => expect(result.current).toEqual(fullModels));
    fetchMock.mockImplementationOnce(async () => response(empty));
    rerender({ selectedId: "project-a", geometryVersion: "v2" });
    await waitFor(() => expect(result.current).toEqual(emptyModels));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  },
);

it.each(["network", "http", "json"])("clears all previous models on %s failure", async (failure) => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useOptimizationStudy, {
    initialProps: { selectedId: "project-a", geometryVersion: "v1" },
  });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  fetchMock.mockImplementationOnce(async () => {
    if (failure === "network") throw new Error("offline");
    return failure === "http"
      ? new Response("unavailable", { status: 503 })
      : new Response("{not JSON", { status: 200 });
  });
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  await waitFor(() => expect(result.current).toEqual(emptyModels));
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it.each(["ranking", "recommendation", "report", "convergence"] as const)(
  "preserves unaffected projections when the %s artifact is malformed",
  async (key) => {
    const fetchMock = mockFetch();
    fetchMock.mockImplementationOnce(async () => response({ artifacts: { ...artifacts, [key]: { report: 42 } } }));
    const expectedStudy = shapeOptimizationStudy(
      key === "ranking" ? 42 : ranking,
      key === "recommendation" ? 42 : recommendation,
      key === "report" ? 42 : report,
    );
    const { result } = renderHook(() => useOptimizationStudy({ selectedId: "project-a" }));
    await waitFor(() => expect(result.current).toEqual({
      editComparison: null,
      optimizationStudy: expectedStudy,
      optimizationConvergence: key === "convergence" ? null : fullModels.optimizationConvergence,
    }));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  },
);

it("retains convergence when malformed study metrics throw during projection", async () => {
  const fetchMock = mockFetch();
  // Valid JSON, but String(metric) cannot coerce an object with both coercion methods shadowed.
  const brokenRanking = {
    candidates: [{ candidate_id: "bad", rank: 1, metrics: { mass: { toString: 0, valueOf: 0 } } }],
  };
  fetchMock.mockImplementationOnce(async () => response({
    artifacts: { ...artifacts, ranking: { report: brokenRanking } },
  }));
  const { result } = renderHook(() => useOptimizationStudy({ selectedId: "project-a" }));
  await waitFor(() => expect(result.current).toEqual({
    ...emptyModels,
    optimizationConvergence: fullModels.optimizationConvergence,
  }));
});

it("withdraws edit decisions immediately on refresh and never restores a late previous project", async () => {
  const fetchMock = mockFetch();
  const data = { ...summary, edit_comparison: { status: "current", reason: "first" } };
  fetchMock.mockResolvedValueOnce(response(data));
  const { result, rerender } = renderHook(useOptimizationStudy, {
    initialProps: { selectedId: "a", geometryVersion: "1" },
  });
  await waitFor(() => expect(result.current.editComparison).toEqual(data.edit_comparison));
  const pending = deferredResponse();
  fetchMock.mockReturnValueOnce(pending.promise);
  rerender({ selectedId: "a", geometryVersion: "2" });
  expect(result.current).toEqual(fullModels);
  rerender({ selectedId: "b", geometryVersion: "1" });
  expect(result.current).toEqual(emptyModels);
  await waitFor(() => expect(result.current).toEqual(fullModels));
  await act(async () => pending.resolve(response(data)));
  expect(result.current.editComparison).toBeNull();
});

it("retains models during geometry refresh and ignores a late superseded version", async () => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useOptimizationStudy, {
    initialProps: { selectedId: "project-a", geometryVersion: "v1" },
  });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  const oldVersion = deferredResponse();
  const newVersion = deferredResponse();
  fetchMock.mockImplementationOnce(() => oldVersion.promise).mockImplementationOnce(() => newVersion.promise);
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  expect(result.current).toEqual(fullModels);
  rerender({ selectedId: "project-a", geometryVersion: "v3" });
  expect(fetchMock.mock.calls[1][1]?.signal?.aborted).toBe(true);
  await act(async () => { newVersion.resolve(response({ artifacts: {} })); });
  await waitFor(() => expect(result.current).toEqual(emptyModels));
  await act(async () => { oldVersion.resolve(response()); });
  expect(result.current).toEqual(emptyModels);
  expect(fetchMock).toHaveBeenCalledTimes(3);
});

it.each(["success", "failure"])("resets on project switch and ignores a late old-project %s", async (outcome) => {
  const fetchMock = mockFetch();
  const { result, rerender } = renderHook(useOptimizationStudy, {
    initialProps: { selectedId: "project-a", geometryVersion: "v1" },
  });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  const oldProject = deferredResponse();
  const newProject = deferredResponse();
  fetchMock.mockImplementationOnce(() => oldProject.promise).mockImplementationOnce(() => newProject.promise);
  rerender({ selectedId: "project-a", geometryVersion: "v2" });
  rerender({ selectedId: "project-b", geometryVersion: "v1" });
  expect(result.current).toEqual(emptyModels);
  expect(fetchMock.mock.calls[1][1]?.signal?.aborted).toBe(true);
  expect(fetchMock.mock.calls[2][0]).toBe("/api/projects/project-b/design-study/summary");
  expect(fetchMock.mock.calls[2][1]?.signal?.aborted).toBe(false);
  await act(async () => { newProject.resolve(response()); });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  await act(async () => {
    oldProject.resolve(outcome === "success" ? response({ artifacts: {} }) : new Response("old failure", { status: 503 }));
  });
  expect(result.current).toEqual(fullModels);
  expect(fetchMock).toHaveBeenCalledTimes(3);
});

it.each(["project-b", null])("never commits old models after selecting %s", async (selectedId) => {
  const fetchMock = mockFetch();
  const committed: ReturnType<typeof useOptimizationStudy>[] = [];
  const { result, rerender } = renderHook((args: Args) => {
    const models = useOptimizationStudy(args);
    useLayoutEffect(() => { committed.push(models); });
    return models;
  }, { initialProps: { selectedId: "project-a", geometryVersion: "v1" } as Args });
  await waitFor(() => expect(result.current).toEqual(fullModels));
  const pending = deferredResponse();
  fetchMock.mockImplementationOnce(() => pending.promise);
  committed.length = 0;

  rerender({ selectedId, geometryVersion: "v1" });

  expect(committed.length).toBeGreaterThan(0);
  for (const models of committed) expect(models).toEqual(emptyModels);
});

it("aborts on unmount and skips projections even if the transport resolves afterward", async () => {
  const fetchMock = mockFetch();
  const pending = deferredResponse();
  fetchMock.mockImplementationOnce(() => pending.promise);
  const projection = vi.spyOn(convergenceProjection, "shapeOptimizationConvergence");
  const { unmount } = renderHook(() => useOptimizationStudy({ selectedId: "project-a" }));
  const signal = fetchMock.mock.calls[0][1]?.signal;
  expect(signal?.aborted).toBe(false);
  unmount();
  expect(signal?.aborted).toBe(true);
  await act(async () => { pending.resolve(response()); });
  expect(projection).not.toHaveBeenCalled();
});
