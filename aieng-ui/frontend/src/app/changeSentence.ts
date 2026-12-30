import type { ChangeFact, ChangeRecord } from "../types";
import type { Language } from "../i18n";
import { directionLabel } from "./modelTree";

const MAX_FACTS = 3;

const WORDS = {
  en: {
    outer: "outer diameter", depth: (diameter: string) => `Ø${diameter} mm counterbore depth`,
    removedShoulder: ", shoulder removed", addedShoulder: ", shoulder added",
    whole: "Model", diameter: "diameter", size: "size", moved: "moved", added: "added", removed: "removed", changed: "changed",
    along: (distance: string, axis: string | null) => (axis ? `moved ${distance} along ${axis}` : `moved ${distance}`),
    resized: (distance: string, axis: string, larger: boolean) => `${distance} mm ${larger ? "larger" : "smaller"} along ${axis}`,
    places: (count: number) => ` (${count} places)`,
    colon: ": ", stop: ". ", list: ", ",
    more: (count: number) => `${count} more ${count === 1 ? "change" : "changes"}. `,
    earlier: "Other edits came before this one. ",
    unexpected: (parts: string) => `Also changed, though not asked for: ${parts}.`,
    nothingElse: "Nothing else changed.",
    unknown: "The model changed, but what changed could not be determined.",
    faces: (count: number) => `${count} ${count === 1 ? "face" : "faces"} flagged for review. Face IDs can change without a shape change. `,
    none: "The shape did not change.",
  },
  "zh-CN": {
    outer: "外径", depth: (diameter: string) => `Ø${diameter} mm 沉孔深度`,
    removedShoulder: "，已移除台阶", addedShoulder: "，已新增台阶",
    whole: "模型", diameter: "直径", size: "尺寸", moved: "已移动", added: "已新增", removed: "已删除", changed: "已改动",
    along: (distance: string, axis: string | null) => (axis ? `沿 ${axis} 移动 ${distance}` : `移动 ${distance}`),
    resized: (distance: string, axis: string, larger: boolean) => `沿 ${axis} ${larger ? "增大" : "减小"} ${distance} mm`,
    places: (count: number) => `（${count} 处）`,
    colon: "：", stop: "。", list: "、",
    more: (count: number) => `另有 ${count} 处改动。`,
    earlier: "在这之前还有其他修改。",
    unexpected: (parts: string) => `这些零件也变了，但不在要求之内：${parts}。`,
    nothingElse: "其他部分没有变化。",
    unknown: "模型已改动，但无法确定改了什么。",
    faces: (count: number) => `${count} 个面待核对。形状不变时，面编号也可能改变。`,
    none: "形状没有变化。",
  },
};

const quantity = (value: number) => String(Number(value.toFixed(3)));
const isVector = (value: unknown): value is number[] => Array.isArray(value) && value.length === 3;

function factText(fact: ChangeFact, words: (typeof WORDS)["en"]): string {
  const part = (fact.part ?? words.whole) + words.colon;
  const places = fact.count && fact.count > 1 ? words.places(fact.count) : "";
  const unit = fact.unit ? ` ${fact.unit}` : "";
  const { before, after } = fact;
  if (fact.kind === "part_added") return part + words.added;
  if (fact.kind === "part_removed") return part + words.removed;
  if (fact.kind === "position") {
    if (!isVector(before) || !isVector(after)) return part + words.moved + places;
    const step = after.map((value, axis) => value - before[axis]);
    return part + words.along(quantity(Math.hypot(...step)) + unit, axisOnly(step)) + places;
  }
  if (typeof before === "number" && typeof after === "number") {
    const change = ` ${quantity(before)} → ${quantity(after)}${unit}${places}`;
    if (fact.kind === "counterbore_depth" && typeof fact.diameter_mm === "number") {
      const shoulder = fact.removed_shoulder ? words.removedShoulder : fact.added_shoulder ? words.addedShoulder : "";
      return part + words.depth(quantity(fact.diameter_mm)) + change + shoulder;
    }
    if (fact.kind === "diameter") return part + (fact.surface === "outer" ? words.outer : words.diameter) + change;
    if (fact.kind === "size") return part + words.size + change;
  }
  return part + words.changed + places;
}

function axisOnly(step: number[]): string | null {
  const label = directionLabel(step);
  return label?.startsWith("[") ? null : label;
}

/** Parts the edit was meant to change, by how much their overall size grew or shrank. */
function resizedParts(change: ChangeRecord, words: (typeof WORDS)["en"]): string[] {
  return (change.regression_diff?.changed ?? []).filter((part) => part.expected !== false).flatMap((part) => {
    const steps = (["x", "y", "z"] as const).flatMap((axis) => {
      const step = part.size_delta_mm?.[axis] ?? 0;
      return Math.abs(step) >= 0.001 ? [words.resized(quantity(Math.abs(step)), axis.toUpperCase(), step > 0)] : [];
    });
    return steps.length ? [part.part + words.colon + steps.join(words.list)] : [];
  });
}

/**
 * What the last change did, in words. "Nothing else changed" is said only when the
 * record was verified and the change is the only one since the user last looked.
 */
export function changeSentence(change: ChangeRecord, language: Language, missedEdits = false): string {
  const words = WORDS[language];
  const facts = change.facts ?? [];
  const verified = change.certainty === "known";
  const earlier = missedEdits ? words.earlier : "";
  const unexpected = change.unexpected_parts?.length ? words.unexpected(change.unexpected_parts.join(words.list)) : "";
  const faces = change.changed_face_ids?.length ?? 0;
  const resized = facts.length ? [] : resizedParts(change, words);
  if (resized.length) {
    const more = resized.length > MAX_FACTS ? words.more(resized.length - MAX_FACTS) : "";
    return (resized.slice(0, MAX_FACTS).map((text) => text + words.stop).join("") + more + earlier + unexpected).trim();
  }
  if (!facts.length && faces) return (words.faces(faces) + earlier + unexpected).trim();
  if (!facts.length) return (earlier + (unexpected || (verified ? words.none : words.unknown))).trim();
  const shown = facts.slice(0, MAX_FACTS).map((fact) => factText(fact, words) + words.stop).join("");
  const more = facts.length > MAX_FACTS ? words.more(facts.length - MAX_FACTS) : "";
  const rest = unexpected || (verified && !missedEdits ? words.nothingElse : "");
  return (shown + more + earlier + rest).trim();
}
