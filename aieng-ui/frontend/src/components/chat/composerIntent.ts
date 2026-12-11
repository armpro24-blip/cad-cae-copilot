/** Wire types/constants retained for persisted embedded-chat metadata. */
export const COMPOSER_COMMANDS = ["build", "modify", "critique", "explain", "simulate"] as const;

export type ComposerCommand = (typeof COMPOSER_COMMANDS)[number];

export type ComposerIntentError = "unknown_command";

export type ComposerIntent = {
  /** The original, unmodified input. */
  rawText: string;
  /** The recognized command, or null when the input is plain text / unknown. */
  command: ComposerCommand | null;
  /** The raw "/token" as typed (e.g. "/build", "/foo"), or null when no leading slash. */
  commandRaw: string | null;
  /** The argument/prompt text after the command token (input itself when no command). */
  text: string;
  /** Non-fatal parse problems (e.g. an unknown command name). */
  errors: ComposerIntentError[];
};

/** Recognized mention kinds carried as composer-intent metadata. */
export const COMPOSER_MENTION_KINDS = ["workspace", "project", "artifact", "part", "face"] as const;

export type ComposerMentionKind = (typeof COMPOSER_MENTION_KINDS)[number];

export type ComposerMention = {
  kind: ComposerMentionKind;
  /** The full "@kind:value" token as typed. */
  raw: string;
  /** The id after the colon, when present. */
  value?: string;
};

/**
 * The wire-shape carried through the send pipeline (chat message `extra` and the
 * autopilot run request). Intentionally free of UI-only state and of start/end
 * indices — it records *what was intended*, not how it was typed. `command` is
 * null for plain input; `text` preserves the original (incl. non-ASCII) text.
 */
export type ComposerIntentMetadata = {
  command: ComposerCommand | null;
  commandRaw: string | null;
  text: string;
  mentions: ComposerMention[];
  errors: string[];
};

export type ComposerCommandSuggestion = {
  command: ComposerCommand;
  /** Conservative 0..1 score; higher when the keyword leads the input. */
  confidence: number;
  /** The keyword that triggered the suggestion (for display / debugging). */
  reason: string;
};
