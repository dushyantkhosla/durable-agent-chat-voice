/* Pure list operations for the hot-memory document (agent.memory).
 * No external imports: safe to unit-test with plain Node, no Harness needed. */

export type MemoryItem = { id: string; text: string; updatedAt: number };
export type MemoryState = { items: MemoryItem[] };

export function renderMemory(state: Readonly<MemoryState> | undefined): string | undefined {
  if (!state?.items.length) return undefined;
  return state.items.map((item) => `- [${item.id}] ${item.text}`).join('\n');
}

export const MAX_MEMORY_ITEMS = 50;
/** Hot-memory facts are one-liners; ~80 words is enough for a standing preference. */
export const MAX_MEMORY_ITEM_CHARS = 500;

export type UpsertMemoryInput = {
  text: string;
  /** Optional explicit id. Blank/whitespace-only is treated as absent. */
  id?: string;
  now?: number;
  generateId?: () => string;
};

export type UpsertMemoryResult = { items: MemoryItem[]; id: string };

function fallbackId(): string {
  return `mem-${Math.random().toString(36).slice(2, 10)}`;
}

/** Evict least-recently-updated items until within capacity. Ties break toward the oldest-inserted. */
export function evictMemoryItems(items: MemoryItem[], max = MAX_MEMORY_ITEMS): MemoryItem[] {
  while (items.length > max) {
    let oldest = 0;
    for (let i = 1; i < items.length; i++) {
      if (items[i]!.updatedAt < items[oldest]!.updatedAt) oldest = i;
    }
    items.splice(oldest, 1);
  }
  return items;
}

/**
 * Insert or update one memory item, keeping ids unique.
 *
 * - Blank text (after trim) throws.
 * - Text longer than MAX_MEMORY_ITEM_CHARS (after trim) throws.
 * - An explicit id matching existing item(s) corrects the first match in place
 *   (new text + now) and drops any duplicate-id leftovers.
 * - Otherwise, case-insensitive text match touches updatedAt and returns that id.
 * - Otherwise appends a new item (explicit trimmed id or generated).
 * - Duplicate text under a different id is removed so facts are not stored twice.
 * - Over capacity, the least-recently-updated item(s) are evicted.
 * Mutates and returns the same array for easy use inside a doc transaction.
 */
export function upsertMemoryItem(items: MemoryItem[], input: UpsertMemoryInput): UpsertMemoryResult {
  const text = input.text.trim();
  if (!text) throw new Error('Nothing to remember: text is empty.');
  if (text.length > MAX_MEMORY_ITEM_CHARS) {
    throw new Error(
      `Memory item is too long (${text.length} characters; max ${MAX_MEMORY_ITEM_CHARS}). Shorten the fact and try again.`
    );
  }
  const now = input.now ?? Date.now();
  const explicitId = input.id?.trim() || undefined;

  if (explicitId) {
    const first = items.findIndex((item) => item.id === explicitId);
    if (first !== -1) {
      items[first]!.text = text;
      items[first]!.updatedAt = now;
      const kept = items[first]!;
      const rest = items.filter(
        (item, index) => index !== first && item.id !== explicitId && item.text.toLowerCase() !== text.toLowerCase()
      );
      items.length = 0;
      items.push(kept, ...rest);
      evictMemoryItems(items);
      return { items, id: explicitId };
    }
  }

  const byText = items.find((item) => item.text.toLowerCase() === text.toLowerCase());
  if (byText) {
    byText.updatedAt = now;
    return { items, id: byText.id };
  }

  let nextId = explicitId ?? (input.generateId ?? fallbackId)();
  if (!nextId.trim()) throw new Error('Nothing to remember: text is empty.');
  nextId = nextId.trim();
  if (items.some((item) => item.id === nextId)) {
    const gen = input.generateId ?? fallbackId;
    do {
      nextId = gen().trim();
    } while (!nextId || items.some((item) => item.id === nextId));
  }
  items.push({ id: nextId, text, updatedAt: now });
  evictMemoryItems(items);
  return { items, id: nextId };
}
