/** @vitest-environment happy-dom */
import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ModelViewer } from "./ModelViewer";

vi.mock("three", async (original) => ({
  ...await original<typeof import("three")>(),
  WebGLRenderer: class { constructor() { throw new Error("Error creating WebGL context."); } },
}));
afterEach(cleanup);

it("explains a missing WebGL context instead of taking down the workbench", () => {
  const props = { highlightedFaceIds: new Set(), brepSnapshot: null, selection: [] } as unknown as React.ComponentProps<typeof ModelViewer>;
  const view = render(<><p>Project tree</p><ModelViewer {...props} /></>);
  expect(view.getByText(/WebGL/)).toBeTruthy();
  expect(view.getByText("Project tree")).toBeTruthy();
});
