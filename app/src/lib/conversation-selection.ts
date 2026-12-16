import type { ConversationSummary } from '$lib/types';

export const SELECTED_CONVERSATION_KEY = 'agent.selectedConversation';

/** Read the shared conversation selection (never touches Pi Durable state). */
export function readStoredConversationId(): number | null {
  if (typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(SELECTED_CONVERSATION_KEY);
    if (!raw) return null;
    const id = Number(raw);
    return Number.isSafeInteger(id) && id > 0 ? id : null;
  } catch {
    return null;
  }
}

/** Persist the shared conversation selection used by both Chat and Voice. */
export function storeConversationId(id: number): void {
  try {
    localStorage.setItem(SELECTED_CONVERSATION_KEY, String(id));
  } catch {
    // Storage may be unavailable (private mode); selection still works in memory.
  }
}

/** Conversations come newest-first from the API; pick the latest defensively. */
export function latestConversation(conversations: ConversationSummary[]): ConversationSummary | null {
  if (conversations.length === 0) return null;
  return [...conversations].sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0) || b.id - a.id)[0] ?? null;
}

async function readJson<T>(response: Response): Promise<T & { error?: string }> {
  const data = (await response.json().catch(() => ({}))) as T & { error?: string };
  if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
  return data;
}

/**
 * Resolve the conversation shared by Chat and Voice:
 * stored selection -> latest existing conversation -> newly created conversation.
 */
export async function resolveSelectedConversation(
  createIfMissing = true
): Promise<{ id: number; created: boolean }> {
  const data = await readJson<{ conversations?: ConversationSummary[] }>(
    await fetch('/api/conversations')
  );
  const conversations = Array.isArray(data.conversations) ? data.conversations : [];
  const stored = readStoredConversationId();
  const selected = stored !== null ? conversations.find((conversation) => conversation.id === stored) : undefined;
  if (selected) return { id: selected.id, created: false };

  const latest = latestConversation(conversations);
  if (latest) {
    storeConversationId(latest.id);
    return { id: latest.id, created: false };
  }

  if (!createIfMissing) throw new Error('No conversation available');
  const created = await readJson<{ id?: number }>(await fetch('/api/conversations', { method: 'POST' }));
  if (typeof created.id !== 'number') throw new Error('Could not create a conversation');
  storeConversationId(created.id);
  return { id: created.id, created: true };
}
