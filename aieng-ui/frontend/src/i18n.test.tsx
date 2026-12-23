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
  it("leaves unknown text with numbers alone", () => {
    expect(translateText("Al6061-T6", "zh-CN")).toBe("Al6061-T6");
  });
});
