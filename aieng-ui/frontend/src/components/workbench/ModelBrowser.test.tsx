// @vitest-environment happy-dom
import { render } from "@testing-library/react";
import { expect, it } from "vitest";

import { ModelBrowser } from "./ModelBrowser";

it("offers a read-only preview only for readable imported checks", () => {
  const props = { brep: null, setup: null, regions: null, selection: [], onSelect: () => {} };
  const view = render(<ModelBrowser {...props} planStatus="unverified" />);
  expect(view.getByText(/Imported checks: unverified/)).toBeTruthy();
  expect(view.getByText(/did not apply or run/)).toBeTruthy();
  expect(view.getByText(/read-only preview/)).toBeTruthy();

  view.rerender(<ModelBrowser {...props} planStatus="embedded_unverified" />);
  expect(view.getByText(/Historical checks: unverified/)).toBeTruthy();
  expect(view.queryByText(/fresh export|read-only preview/)).toBeNull();

  view.rerender(<ModelBrowser {...props} planStatus="invalid_or_unreadable" />);
  expect(view.getByText(/fresh export/)).toBeTruthy();
  expect(view.queryByText(/read-only preview/)).toBeNull();

  view.rerender(<ModelBrowser {...props} />);
  expect(view.queryByText(/imported checks/i)).toBeNull();
  // Nothing set up and nothing solved: no empty lists.
  expect(view.queryByText(/Loads and supports|Hot spots/)).toBeNull();
});
