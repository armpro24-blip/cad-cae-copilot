import { describe, expect, it } from "vitest";

import { translateText } from "./i18n";

describe("translateText", () => {
  it("puts each number back in its place", () => {
    expect(translateText("3 runs, 18 events", "zh-CN")).toBe("3 次运行，18 个事件");
    expect(translateText("Show 4 look-ups", "zh-CN")).toBe("显示 4 条查询");
  });
  it("ignores spaces around a label", () => {
    expect(translateText("Peak stress ", "zh-CN")).toBe("最大应力 ");
  });
  it("translates around names and keeps them", () => {
    expect(translateText("near top cover", "zh-CN")).toBe("靠近 top cover");
    expect(translateText("rib_main top", "zh-CN")).toBe("rib_main 顶面");
    expect(translateText("Revoke cae.run_solver for project p1", "zh-CN")).toBe("撤销工程 p1 的授权：cae.run_solver");
    expect(translateText("plane · 6,400.5 mm² · faces −X", "zh-CN")).toBe("平面 · 6,400.5 mm² · 朝向 −X");
    expect(translateText("bolt holes · face_009; bolt holes · face_010", "zh-CN")).toBe("螺栓孔 · face_009；螺栓孔 · face_010");
  });
  it("translates a sentence whole or not at all", () => {
    expect(translateText("Runner allowed; faces and Materials unknown", "zh-CN")).toBe("Runner allowed; faces and Materials unknown");
  });
  it("leaves English alone in English", () => {
    expect(translateText("near bracket", "en")).toBe("near bracket");
  });
  it("leaves unknown text with numbers alone", () => {
    expect(translateText("Al6061-T6", "zh-CN")).toBe("Al6061-T6");
  });
});
