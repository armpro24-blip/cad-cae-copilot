import { expect, test } from "vitest";

import type { ChatHistoryItem } from "../../appTypes";
import { chatItemExtra, persistedMessageToChatItem } from "../../app/chatStateUtils";
import type { ComposerIntentMetadata } from "./composerIntent";

test("persisted composer metadata and client id roundtrip without parsing", () => {
  const metadata: ComposerIntentMetadata = {
    command: "modify",
    commandRaw: "/modify",
    text: "调整 @face:f_top",
    mentions: [{ kind: "face", raw: "@face:f_top", value: "f_top" }],
    errors: ["legacy_warning"],
  };
  const item: ChatHistoryItem = {
    id: "local-123",
    role: "user",
    body: "/modify 调整 @face:f_top",
    createdAt: "2026-06-03T00:00:00.000Z",
    mode: "runtime",
    composerIntent: metadata,
  };
  const extra = chatItemExtra(item)!;
  expect(extra).toEqual({ client_id: "local-123", composer_intent: metadata });

  // Roundtrip back from a persisted message restores composerIntent.
  const restored = persistedMessageToChatItem({
    id: 7,
    project_id: "p1",
    role: "user",
    content: item.body,
    created_at: "2026-06-03T00:00:00.000Z",
    extra,
  });
  expect(restored.composerIntent).toEqual(metadata);
  expect(restored.id).toBe("db-7");
  expect(restored.body).toBe(item.body);
});

test("persisted messages without composer metadata remain compatible", () => {
  const legacy = persistedMessageToChatItem({
    id: 8,
    project_id: "p1",
    role: "user",
    content: "hello",
    created_at: "2026-06-03T00:00:00.000Z",
    extra: { client_id: "x" },
  });
  expect(legacy.composerIntent).toBeUndefined();
  expect(legacy.body).toBe("hello");
});
