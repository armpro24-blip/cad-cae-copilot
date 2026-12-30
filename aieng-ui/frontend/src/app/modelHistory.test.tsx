/** @vitest-environment happy-dom */
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import type { PickedFace } from "../appTypes";
import { useEditDiff, type ModelRevision } from "./useEditDiff";
import { useModelHistory } from "./useModelHistory";
import { useSharedSelection } from "./useSharedSelection";

vi.mock("../api", () => ({ api: { undo: vi.fn(), putSelection: vi.fn(), getSelection: vi.fn(), getEditDiff: vi.fn() } }));

const at = (revisionId: string, from?: string, projectId = "p1"): ModelRevision => ({
  projectId, version: "v", geometryId: "g", revisionId, canUndo: true, canRedo: false,
  change: from ? { from_revision_id: from, to_revision_id: revisionId, changed_face_ids: ["face_009"] } : null,
});

beforeEach(() => { vi.clearAllMocks(); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe("useModelHistory", () => {
  const setNotice = vi.fn();
  const refresh = vi.fn(async () => undefined);
  const mount = (revision: ModelRevision | null) =>
    renderHook((props: { revision: ModelRevision | null }) => useModelHistory({ ...props, setNotice, refresh }), { initialProps: { revision } });

  it("shows the current edit on opening and only counts missed edits in the same project", () => {
    const hook = mount(at("r2", "r1"));
    expect(hook.result.current.shownChange).toMatchObject({ missedEdits: false, change: { changed_face_ids: ["face_009"] } });
    hook.rerender({ revision: at("r3", "r2") });
    expect(hook.result.current.shownChange).toMatchObject({ missedEdits: false, change: { to_revision_id: "r3" } });
    hook.rerender({ revision: at("r5", "r4") });
    expect(hook.result.current.shownChange?.missedEdits).toBe(true);
    hook.rerender({ revision: at("x1", "x0", "p2") });
    expect(hook.result.current.shownChange).toMatchObject({ missedEdits: false, change: { to_revision_id: "x1" } });
  });

  it("says nothing about the first model, which has no earlier one", () => {
    const first = at("0", "0");
    first.change = { from_revision_id: "0", to_revision_id: "0", from_geometry_id: null, certainty: "unknown", facts: [] };
    expect(mount(first).result.current.shownChange).toBeNull();
  });

  it("keeps dismissal across reopen only for the same project and edit", () => {
    const first = mount(at("r2", "r1", "dismissed"));
    act(() => first.result.current.dismissChange());
    first.unmount();
    const hook = mount(at("r2", "r1", "dismissed"));
    expect(hook.result.current.shownChange).toBeNull();
    hook.rerender({ revision: at("r2", "r1", "other") });
    expect(hook.result.current.shownChange).not.toBeNull();
    hook.rerender({ revision: at("r3", "r2", "dismissed") });
    expect(hook.result.current.shownChange).not.toBeNull();
  });

  it.each([["old", "g"], ["r2", "old"]])("ignores stale target %s / %s", async (to_revision_id, to_geometry_id) => {
    const data = { available: true, revision_id: "r2", geometry_id: "g", to_revision_id, to_geometry_id };
    vi.mocked(api.getEditDiff).mockResolvedValue(data);
    const hook = renderHook(() => useEditDiff({ selectedId: "p1" }));
    await waitFor(() => expect(hook.result.current.revision?.change).toBeNull());
  });

  it("drops the old change when the new one was not recorded", () => {
    const hook = mount(at("r1"));
    hook.rerender({ revision: at("r2", "r1") });
    hook.rerender({ revision: at("r3") });
    expect(hook.result.current.shownChange).toBeNull();
  });

  it("undoes the revision on screen and reports loads that no longer fit", async () => {
    vi.mocked(api.undo).mockResolvedValue({ status: "ok", unbound: ["load_001"] });
    const hook = mount(at("r2", "r1"));
    await act(() => hook.result.current.step(false));
    expect(api.undo).toHaveBeenCalledWith("p1", "r2", false);
    expect(refresh).toHaveBeenCalledWith("p1");
    expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: "info" }));
  });

  it.each([
    ["an HTTP error", () => Promise.reject(new Error('{"detail":{"code":"revision_changed"}}'))],
    ["a refusal in the response", () => Promise.resolve({ status: "error", code: "revision_changed" })],
  ])("says why an undo was refused, from %s, and reloads", async (_, answer) => {
    vi.mocked(api.undo).mockImplementation(answer);
    const hook = mount(at("r2", "r1"));
    await act(() => hook.result.current.step(false));
    expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ tone: "error", detail: expect.stringMatching(/changed in the meantime/) }));
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});

it("shows the backend's own words for a refusal it does not know", async () => {
  vi.mocked(api.undo).mockResolvedValue({ status: "error", code: "wrong_direction", message: "Operation not available." });
  const setNotice = vi.fn();
  const hook = renderHook(() => useModelHistory({ revision: at("r2"), setNotice, refresh: async () => undefined }));
  await act(() => hook.result.current.step(true));
  expect(setNotice).toHaveBeenCalledWith(expect.objectContaining({ title: "Redo failed", detail: "Operation not available." }));
});

describe("useSharedSelection", () => {
  const hole: PickedFace = { pointer: "@face:face_009", label: "face_009", surface_type: "cylinder", roles: [], detail: "cylinder" };
  type Props = Parameters<typeof useSharedSelection>[0];
  const defaults = {
    touched: true, selectionVersion: 0, restoreSelection: vi.fn(),
    brepSnapshot: { faces: { face_009: { id: "face_009" } }, groups: {}, featureFaces: {} },
  };
  const saved = {
    geometry_id: "g", revision_id: "r1", selection_state: "current",
    selection: { items: [{ pointer: hole.pointer, kind: "face", face_ids: ["face_009"] }] },
  } satisfies Awaited<ReturnType<typeof api.getSelection>>;
  const mount = (props: Partial<Props>) => renderHook((next: Props) => useSharedSelection(next), {
    initialProps: { ...defaults, revision: at("r1"), selection: [hole], view: { right: [1, 0, 0], up: [0, 0, 1] }, ready: true, ...props },
  });

  it("stores the selection with the revision it was made on, then its clearing", async () => {
    vi.mocked(api.getSelection).mockResolvedValue(saved);
    vi.mocked(api.putSelection).mockResolvedValue({});
    const hook = mount({});
    expect(hook.result.current).toBe(false);
    await waitFor(() => expect(hook.result.current).toBe(true));
    expect(api.putSelection).toHaveBeenCalledWith("p1", expect.objectContaining({
      revision_id: "r1", view: { right: [1, 0, 0], up: [0, 0, 1] },
      items: [{ pointer: "@face:face_009", kind: "face", label: "face_009", face_ids: ["face_009"], detail: "cylinder" }],
    }), expect.anything());
    hook.rerender({ ...defaults, revision: at("r1"), selection: [], view: null, ready: true });
    expect(hook.result.current).toBe(false);
    await waitFor(() => expect(api.putSelection).toHaveBeenLastCalledWith("p1", expect.objectContaining({ items: [] }), expect.anything()));
  });

  it.each<[string, Partial<Props>]>([
    ["the backend reports no revision", { revision: null }],
    ["the faces of a new shape are still being read", { ready: false }],
  ])("sends nothing while %s", async (_, props) => {
    vi.useFakeTimers();
    mount(props);
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(api.putSelection).not.toHaveBeenCalled();
  });

  it("reconciles a conflict without clearing the winner", async () => {
    vi.mocked(api.putSelection).mockRejectedValue(new Error("409"));
    vi.mocked(api.getSelection).mockResolvedValue(saved);
    const loser = [{ ...hole, pointer: "@face:other" }];
    const hook = mount({ selection: loser });
    await waitFor(() => expect(defaults.restoreSelection).toHaveBeenCalledWith(loser, [
      expect.objectContaining({ pointer: hole.pointer }),
    ]));
    expect(hook.result.current).toBe(false);
    expect(api.putSelection).toHaveBeenCalledTimes(1);
  });

  it("never confirms or restores a response for another revision", async () => {
    vi.mocked(api.getSelection).mockResolvedValue({ ...saved, revision_id: "r2" });
    const hook = mount({ touched: false });
    await act(async () => undefined);
    expect(hook.result.current).toBe(false);
    expect(defaults.restoreSelection).not.toHaveBeenCalled();
    expect(api.putSelection).not.toHaveBeenCalled();
  });
});
