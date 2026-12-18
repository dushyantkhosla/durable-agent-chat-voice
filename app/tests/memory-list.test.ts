// No-dependency test for the pure hot-memory list helpers.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/memory-list.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_MEMORY_ITEM_CHARS,
  MAX_MEMORY_ITEMS,
  evictMemoryItems,
  upsertMemoryItem,
  type MemoryItem
} from '../src/lib/server/agent/memory-list.ts';

const item = (id: string, text: string, updatedAt: number): MemoryItem => ({ id, text, updatedAt });

describe('upsertMemoryItem', () => {
  it('appends a new fact with a generated id', () => {
    const items: MemoryItem[] = [];
    const { id } = upsertMemoryItem(items, { text: ' Prefers concise answers ', now: 10, generateId: () => 'mem-1' });
    assert.equal(id, 'mem-1');
    assert.deepEqual(items, [{ id: 'mem-1', text: 'Prefers concise answers', updatedAt: 10 }]);
  });

  it('re-saving identical text (case-insensitive) touches updatedAt without duplicating', () => {
    const items = [item('a', 'Lives in Berlin', 5)];
    const { id } = upsertMemoryItem(items, { text: 'lives in BERLIN', now: 9 });
    assert.equal(id, 'a');
    assert.equal(items.length, 1);
    assert.equal(items[0]!.updatedAt, 9);
  });

  it('explicit id corrects the stored fact in place', () => {
    const items = [item('a', 'Lives in Berlin', 5), item('b', 'Prefers concise answers', 6)];
    const { id } = upsertMemoryItem(items, { text: 'Lives in Lisbon', id: 'a', now: 7 });
    assert.equal(id, 'a');
    assert.deepEqual(items.map((i) => i.text), ['Lives in Lisbon', 'Prefers concise answers']);
    assert.equal(items[0]!.updatedAt, 7);
  });

  it('repairs legacy duplicate ids: keeps the first, drops the rest', () => {
    const items = [item('a', 'Old one', 1), item('b', 'Other', 2), item('a', 'Old two', 3)];
    const { id } = upsertMemoryItem(items, { text: 'Corrected', id: 'a', now: 4 });
    assert.equal(id, 'a');
    assert.deepEqual(items.map((i) => i.id), ['a', 'b']);
    assert.equal(items[0]!.text, 'Corrected');
  });

  it('uses a trimmed explicit id for new facts and rejects blank text', () => {
    const items: MemoryItem[] = [];
    const { id } = upsertMemoryItem(items, { text: 'Speaks German', id: '  lang  ', now: 1 });
    assert.equal(id, 'lang');
    assert.throws(() => upsertMemoryItem(items, { text: '   ', now: 2 }), /empty/);
  });

  it('rejects facts longer than the per-item character cap without storing them', () => {
    const items: MemoryItem[] = [];
    const overLimit = 'x'.repeat(MAX_MEMORY_ITEM_CHARS + 1);
    assert.throws(
      () => upsertMemoryItem(items, { text: `  ${overLimit}  `, now: 1 }),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.match(error.message, /too long/i);
        assert.match(error.message, new RegExp(String(MAX_MEMORY_ITEM_CHARS)));
        return true;
      }
    );
    assert.deepEqual(items, []);
  });

  it('accepts facts at the cap and rejects over-limit edits without changing the stored fact', () => {
    const maxText = 'y'.repeat(MAX_MEMORY_ITEM_CHARS);
    const items = [item('a', 'Old fact', 1)];
    upsertMemoryItem(items, { text: ` ${maxText} `, id: 'a', now: 2 });
    assert.equal(items[0]!.text, maxText);
    assert.throws(
      () =>
        upsertMemoryItem(items, {
          text: 'z'.repeat(MAX_MEMORY_ITEM_CHARS + 1),
          id: 'a',
          now: 3
        }),
      /too long/i
    );
    assert.equal(items[0]!.text, maxText);
    assert.equal(items[0]!.updatedAt, 2);
  });

  it('evicts least-recently-updated, not oldest-inserted', () => {
    const items: MemoryItem[] = [];
    for (let i = 0; i < MAX_MEMORY_ITEMS; i++) {
      items.push(item(`id-${i}`, `fact ${i}`, 100 + i));
    }
    // Make the oldest-inserted item the most recently used so it must survive.
    items[0]!.updatedAt = 9999;
    const staleId = items[1]!.id; // min updatedAt -> eviction victim
    upsertMemoryItem(items, { text: 'brand new fact', now: 10_000, generateId: () => 'mem-new' });
    assert.equal(items.length, MAX_MEMORY_ITEMS);
    assert.ok(items.some((i) => i.id === 'id-0'), 'recently-touched oldest item survives');
    assert.ok(!items.some((i) => i.id === staleId), 'stalest item evicted');
    assert.ok(items.some((i) => i.id === 'mem-new'));
  });
});

describe('evictMemoryItems', () => {
  it('is a no-op within capacity', () => {
    const items = [item('a', 'x', 1)];
    evictMemoryItems(items);
    assert.equal(items.length, 1);
  });
});
