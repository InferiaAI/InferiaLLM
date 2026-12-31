/** Each browser tab keeps a separate conversation per user, organization and deployment.
 *  If storage is unavailable, the conversation still works in memory. */

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  /** Optional separate reasoning_content returned by some engines. */
  reasoning?: string;
  /** Optional completion token count from usage. */
  tokens?: number;
  /** Client-side wait for the first visible answer in a streamed reply. */
  firstTextMs?: number;
  /** Base64 data URL or remote URL for generated images. Not persisted to sessionStorage. */
  imageUrl?: string;
  timestamp: Date;
}

interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  reasoning?: string;
  tokens?: number;
  firstTextMs?: number;
  timestamp: number; // epoch ms
}

interface StoredThread {
  v: number;
  messages: StoredMessage[];
}

const SCHEMA_VERSION = 1;
const KEY_PREFIX = "inferia.sandbox.chat.v2::";

/** Never restore legacy localStorage records. They have no owner information. */
export function clearSandboxHistory(): void {
  for (const store of ["sessionStorage", "localStorage"] as const) {
    try {
      const storage = window[store];
      for (let i = storage.length - 1; i >= 0; i--) {
        const key = storage.key(i);
        if (key?.startsWith("inferia.sandbox.chat.")) storage.removeItem(key);
      }
    } catch {
      // A blocked storage area must not prevent sign-out or cleanup of the other area.
    }
  }
}

/** Cap stored messages to bound sessionStorage usage. */
export const MAX_MESSAGES = 200;

function keyFor(threadId: string): string {
  return `${KEY_PREFIX}${threadId}`;
}

export function loadChat(threadId: string | null | undefined): ChatMessage[] {
  if (!threadId) return [];
  let raw: string | null;
  try {
    raw = sessionStorage.getItem(keyFor(threadId));
  } catch {
    return [];
  }
  if (!raw) return [];

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return [];
  }

  const thread = parsed as StoredThread | null;
  if (
    !thread ||
    typeof thread !== "object" ||
    thread.v !== SCHEMA_VERSION ||
    !Array.isArray(thread.messages)
  ) {
    return [];
  }

  return thread.messages
    .filter(
      (m): m is StoredMessage =>
        !!m &&
        typeof m === "object" &&
        (m.role === "user" || m.role === "assistant") &&
        typeof m.content === "string",
    )
    .map((m) => ({
      id: typeof m.id === "string" ? m.id : crypto.randomUUID(),
      role: m.role,
      content: m.content,
      reasoning: typeof m.reasoning === "string" ? m.reasoning : undefined,
      tokens: typeof m.tokens === "number" ? m.tokens : undefined,
      firstTextMs: typeof m.firstTextMs === "number" && m.firstTextMs >= 0 ? m.firstTextMs : undefined,
      timestamp: new Date(typeof m.timestamp === "number" ? m.timestamp : 0),
    }));
}

export function saveChat(
  threadId: string | null | undefined,
  messages: ChatMessage[],
): void {
  if (!threadId) return;
  const payload: StoredThread = {
    v: SCHEMA_VERSION,
    messages: messages.slice(-MAX_MESSAGES).map((m) => ({
      id: m.id,
      role: m.role,
      content: m.content,
      reasoning: m.reasoning,
      tokens: m.tokens,
      firstTextMs: m.firstTextMs,
      timestamp: m.timestamp instanceof Date ? m.timestamp.getTime() : Number(m.timestamp) || 0,
    })),
  };
  try {
    sessionStorage.setItem(keyFor(threadId), JSON.stringify(payload));
  } catch {
    // quota exceeded / storage unavailable — keep the in-memory copy only.
  }
}

export function clearChat(threadId: string | null | undefined): void {
  if (!threadId) return;
  try {
    sessionStorage.removeItem(keyFor(threadId));
  } catch {
    // ignore
  }
}
