/**
 * @vitest-environment happy-dom
 */
import { act, renderHook } from "@testing-library/react";
import * as THREE from "three";
import { expect, it, vi } from "vitest";

import { I18nProvider, translateText, useI18n } from "../../../i18n";
import type { SolverFieldDescriptor } from "../../../types";
import { useFieldMarkerOverlay } from "./useFieldMarkerOverlay";

const words: string[] = [];
vi.mock("../../viewer/fieldMarkers", () => ({
  buildFieldMarkerGroup: () => {
    words.push(translateText("max 34.10 MPa"));
    return new THREE.Group();
  },
  disposeFieldMarkerGroup: vi.fn(),
}));

it("redraws the callouts in the new language", () => {
  const group = { current: new THREE.Group() };
  const transform = { current: { scale: 1, isGlb: false } } as Parameters<typeof useFieldMarkerOverlay>[3];
  const field = {} as SolverFieldDescriptor;
  const { result } = renderHook(() => {
    useFieldMarkerOverlay(group, true, field, transform, 1);
    return useI18n();
  }, { wrapper: I18nProvider });
  act(() => result.current.setLanguage("zh-CN"));
  act(() => result.current.setLanguage("en"));
  expect(words).toEqual(["max 34.10 MPa", "最大 34.10 MPa", "max 34.10 MPa"]);
  expect(group.current.children).toHaveLength(1);
});
