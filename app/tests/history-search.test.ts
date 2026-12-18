// No-dependency tests for history search indexing and database lifecycle.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/history-search.test.ts
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import type { Context } from '@earendil-works/chord/context';
import type { Harness } from '@earendil-works/pi-durable';
import {
  HISTORY_INDEX_REUSE_MS,
  closeHistoryDb,
  searchHistory
} from '../src/lib/server/agent/memory.ts';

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
    closeHistoryDb();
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

  it('reuses a completed scan within the reuse window, then rescans after it', async () => {
    const store = new FakeHistoryStore();
    store.append(1, 1, 'likes pistachio gelato');
    const harness = store.harness();
    mock.timers.enable({ apis: ['Date'], now: 1_800_000_000_000 });
    try {
      const first = await searchHistory(harness, dataDir, { query: 'pistachio' }, context);
      assert.match(first, /\[pistachio\]/);
      assert.equal(store.scans, 1);

      const reused = await searchHistory(harness, dataDir, { query: 'gelato' }, context);
      assert.match(reused, /\[gelato\]/);
      assert.equal(store.scans, 1);

      store.append(1, 2, 'now prefers mango sorbet');
      const duringReuse = await searchHistory(harness, dataDir, { query: 'sorbet' }, context);
      assert.equal(duringReuse, 'No matching history.');
      assert.equal(store.scans, 1);

      mock.timers.tick(HISTORY_INDEX_REUSE_MS + 1);
      const afterWindow = await searchHistory(harness, dataDir, { query: 'sorbet' }, context);
      assert.match(afterWindow, /conversation=1 entry=2 role=user/);
      assert.match(afterWindow, /\[sorbet\]/);
      assert.equal(store.scans, 2);

      const stillSearchable = await searchHistory(harness, dataDir, { query: 'pistachio' }, context);
      assert.match(stillSearchable, /\[pistachio\]/);
      assert.equal(store.scans, 2);
    } finally {
      mock.timers.reset();
    }
  });

  it('does not reuse completed scan state when the database path changes', async () => {
    const store = new FakeHistoryStore();
    store.append(1, 1, 'alpha entry');
    const harness = store.harness();
    const otherDir = mkdtempSync(join(tmpdir(), 'history-search-other-'));
    try {
      await searchHistory(harness, dataDir, { query: 'alpha' }, context);
      assert.equal(store.scans, 1);

      const result = await searchHistory(harness, otherDir, { query: 'alpha' }, context);
      assert.match(result, /\[alpha\]/);
      assert.equal(store.scans, 2);
    } finally {
      rmSync(otherDir, { recursive: true, force: true });
    }
  });

  it('closes the history database cleanly and reopens on the next search', async () => {
    const store = new FakeHistoryStore();
    store.append(1, 1, 'likes green tea');
    const harness = store.harness();

    const before = await searchHistory(harness, dataDir, { query: 'green' }, context);
    assert.match(before, /\[green\]/);
    assert.equal(store.scans, 1);

    closeHistoryDb();
    closeHistoryDb();

    store.append(1, 2, 'also likes oolong');
    const after = await searchHistory(harness, dataDir, { query: 'oolong' }, context);
    assert.match(after, /\[oolong\]/);
    assert.equal(store.scans, 2);

    const stillThere = await searchHistory(harness, dataDir, { query: 'green' }, context);
    assert.match(stillThere, /\[green\]/);
    assert.equal(store.scans, 2);
  });
});
