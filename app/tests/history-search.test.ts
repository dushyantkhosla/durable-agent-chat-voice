// No-dependency tests for history search indexing and database lifecycle.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/history-search.test.ts
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { Context } from '@earendil-works/chord/context';
import type { Harness } from '@earendil-works/pi-durable';
import { searchHistory } from '../src/lib/server/agent/memory.ts';

type FakeEntry = {
  id: number;
  kind: string;
  model?: Array<{ role: string; content?: unknown; timestamp?: number; toolName?: string }>;
};

class FakeHistoryStore {
  private conversations = new Map<number, FakeEntry[]>();
  scans = 0;
  failNextScan = false;

  append(conversationId: number, id: number, text: string, options: { role?: string; timestamp?: number } = {}): void {
    if (!this.conversations.has(conversationId)) this.conversations.set(conversationId, []);
    this.conversations.get(conversationId)!.push({
      id,
      kind: 'pi.message',
      model: [{ role: options.role ?? 'user', content: text, timestamp: options.timestamp ?? 1_700_000_000_000 }]
    });
  }

  harness(): Harness {
    const tx = {
      scanConversations: async () => {
        this.scans += 1;
        if (this.failNextScan) {
          this.failNextScan = false;
          throw new Error('scan failed');
        }
        return {
          items: [...this.conversations.keys()].sort((a, b) => a - b).map((id) => ({ id })),
          next: undefined
        };
      }
    };
    return {
      commit: async (change: (t: typeof tx) => unknown) => change(tx),
      conversation: async (id: number) => {
        const entries = this.conversations.get(id);
        if (!entries) return undefined;
        return {
          entries: async (query: { minEntryId?: number }) => ({
            items: entries.filter((entry) => query.minEntryId === undefined || entry.id >= query.minEntryId),
            next: undefined
          })
        };
      }
    } as unknown as Harness;
  }
}

const context = {} as Context;

describe('searchHistory indexing', () => {
  let dataDir: string;

  beforeEach(() => {
    dataDir = mkdtempSync(join(tmpdir(), 'history-search-'));
  });

  afterEach(() => {
    rmSync(dataDir, { recursive: true, force: true });
  });

  it('shares one indexing scan across overlapping searches', async () => {
    const store = new FakeHistoryStore();
    store.append(1, 1, 'likes pistachio gelato');
    const harness = store.harness();

    const [first, second] = await Promise.all([
      searchHistory(harness, dataDir, { query: 'pistachio' }, context),
      searchHistory(harness, dataDir, { query: 'gelato' }, context)
    ]);

    assert.match(first, /conversation=1 entry=1 role=user/);
    assert.match(first, /\[pistachio\]/);
    assert.match(second, /conversation=1 entry=1 role=user/);
    assert.match(second, /\[gelato\]/);
    assert.equal(store.scans, 1);
  });

  it('retries indexing after a failed scan instead of caching the failure', async () => {
    const store = new FakeHistoryStore();
    store.append(1, 1, 'prefers jasmine tea');
    const harness = store.harness();

    store.failNextScan = true;
    await assert.rejects(searchHistory(harness, dataDir, { query: 'jasmine' }, context), /scan failed/);

    const result = await searchHistory(harness, dataDir, { query: 'jasmine' }, context);
    assert.match(result, /\[jasmine\]/);
    assert.equal(store.scans, 2);
  });
});
