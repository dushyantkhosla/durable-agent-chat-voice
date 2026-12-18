// No-dependency test for conversation listing pagination and title derivation.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/conversations.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { listConversations } from '../src/lib/server/conversations.ts';

type FakeMessage = { role?: string; content?: unknown; timestamp?: number };
type FakeEntry = { id: number; model: FakeMessage[] };
type FakeConversation = { id: number; entries: FakeEntry[]; parent?: { conversationId: number } };

type Query = { order: 'ascending' | 'descending' };

function paged<T>(items: T[], order: Query['order'], limit: number, cursor: number | undefined) {
  const ordered = order === 'descending' ? [...items].reverse() : items;
  const start = cursor ?? 0;
  const end = start + limit;
  const slice = ordered.slice(start, end);
  return { items: slice, next: end < ordered.length ? end : undefined };
}

function makeRuntime(
  conversations: FakeConversation[],
  recorded = {
    scanLimits: [] as number[],
    entryRequests: [] as Array<{ order: Query['order']; limit: number }>
  }
) {
  const tx = {
    scanConversations: async (query: Query, limit: number, cursor?: number) => {
      recorded.scanLimits.push(limit);
      return paged(conversations, query.order, limit, cursor);
    }
  };
  const harness = {
    commit: async <T>(fn: (t: typeof tx) => Promise<T>) => fn(tx),
    conversation: async (id: number) => {
      const found = conversations.find((c) => c.id === id);
      if (!found) return undefined;
      return {
        id: found.id,
        entries: async (query: Query, limit: number, cursor: number | undefined) => {
          recorded.entryRequests.push({ order: query.order, limit });
          return paged(found.entries, query.order, limit, cursor);
        }
      };
    }
  };
  return { runtime: { harness } as never, recorded };
}

function conversation(id: number, messages: FakeMessage[]): FakeConversation {
  return {
    id,
    entries: messages.map((message, index) => ({ id: index + 1, model: [message] })),
    parent: undefined
  };
}

describe('listConversations', () => {
  it('lists all conversations beyond one scan page, newest-updated first', async () => {
    const conversations = Array.from({ length: 205 }, (_, i) =>
      conversation(i + 1, [{ role: 'user', content: `message ${i + 1}`, timestamp: i + 1 }])
    );
    const { runtime, recorded } = makeRuntime(conversations);
    const summaries = await listConversations(runtime);
    assert.equal(summaries.length, 205);
    assert.equal(summaries[0]!.id, 205);
    assert.equal(summaries[204]!.id, 1);
    assert.ok(recorded.scanLimits.length >= 2, 'scanned more than one page');
  });

  it('derives a title from a later entries page without a fixed 100-entry read', async () => {
    const messages: FakeMessage[] = [];
    for (let i = 0; i < 24; i++) messages.push({ role: 'assistant', content: 'not the title', timestamp: 100 - i });
    messages.push({ role: 'user', content: '  Later   title\nmessage ', timestamp: 50 });
    const { runtime, recorded } = makeRuntime([conversation(1, messages)]);
    const [summary] = await listConversations(runtime);
    assert.equal(summary!.title, 'Later title message');
    const ascendingLimits = recorded.entryRequests.filter((r) => r.order === 'ascending').map((r) => r.limit);
    assert.ok(ascendingLimits.length >= 3, `paged title search (requests: ${ascendingLimits})`);
    assert.ok(ascendingLimits.every((limit) => limit <= 10), `small pages requested (got ${ascendingLimits})`);
    assert.ok(!ascendingLimits.includes(100), 'no fixed-100 read');
  });

  it('truncates long titles at 80 chars and falls back to New conversation', async () => {
    const longTitle = 'x'.repeat(100);
    const conversations = [
      conversation(1, [{ role: 'user', content: longTitle, timestamp: 10 }]),
      conversation(2, [{ role: 'assistant', content: 'only assistant', timestamp: 10 }]),
      conversation(3, [{ role: 'user', content: '   \n  ', timestamp: 10 }])
    ];
    const { runtime } = makeRuntime(conversations);
    const summaries = await listConversations(runtime);
    // Ties on updatedAt fall back to newer id first.
    assert.deepEqual(summaries.map((s) => Number(s.id)), [3, 2, 1]);
    const byId = new Map(summaries.map((s) => [Number(s.id), s.title]));
    assert.equal(byId.get(1), `${'x'.repeat(77)}…`);
    assert.equal(byId.get(2), 'New conversation');
    assert.equal(byId.get(3), 'New conversation');
  });
});
