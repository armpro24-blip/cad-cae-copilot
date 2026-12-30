/** @vitest-environment happy-dom */
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ModelViewer } from "./ModelViewer";
import * as hooks from "./viewer/hooks";
import type { ViewerState } from "./viewer/hooks/useAssetLoader";

vi.mock("three", async (original) => ({
  ...await original<typeof import("three")>(),
  WebGLRenderer: class { constructor() { throw new Error("Error creating WebGL context."); } },
}));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("explains a missing WebGL context instead of taking down the workbench", () => {
  const props = { highlightedFaceIds: new Set(), brepSnapshot: null, selection: [] } as unknown as React.ComponentProps<typeof ModelViewer>;
  const view = render(<><p>Project tree</p><ModelViewer {...props} /></>);
  expect(view.getByText(/WebGL/)).toBeTruthy();
  expect(view.getByText("Project tree")).toBeTruthy();
});

it("labels only the current ready asset beside a proposal, without a field or comparison", () => {
  const scene = hooks.useThreeScene;
  vi.spyOn(hooks, "useThreeScene").mockImplementation(host => scene(host));
  let report!: (state: ViewerState) => void;
  vi.spyOn(hooks, "useAssetLoader").mockImplementation((...args) => { report = args[7]; });
  const props: React.ComponentProps<typeof ModelViewer> = {
    assetUrl: "/preview?v=1", assetFormat: "glb", showSavedModel: true,
    highlightedFaceIds: new Set(), brepSnapshot: null, selection: [], cadGenerationProgress: null,
    onSelect: vi.fn(), onClearSelection: vi.fn(),
  };
  const view = render(<ModelViewer {...props} />);
  const cue = () => view.queryByText("3D view: saved model");
  const asset = { assetUrl: props.assetUrl, assetFormat: props.assetFormat };
  for (const status of ["loading", "error", "ready"] as const) {
    act(() => report({ ...asset, status, detail: "" }));
    expect(Boolean(cue())).toBe(status === "ready");
  }
  for (const override of [
    { assetUrl: "/preview?v=2" }, { assetFormat: "stl" }, { showSavedModel: false },
    { compareGlb: new ArrayBuffer(1) }, { fieldDescriptor: { field_name: "stress" } as typeof props.fieldDescriptor },
  ]) {
    view.rerender(<ModelViewer {...props} {...override} />);
    expect(cue()).toBeNull();
  }
});
