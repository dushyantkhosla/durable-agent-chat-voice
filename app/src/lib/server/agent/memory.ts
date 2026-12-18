import { randomUUID } from 'node:crypto';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { Context } from '@earendil-works/chord/context';
import {
  defineDoc,
  defineTool,
  type ConversationRecord,
  type Cursor,
  type EntryId,
  type EntryRecord,
  type Harness,
  type ToolRegistration
} from '@earendil-works/pi-durable';
import { num, obj, opt, str } from '@earendil-works/pi-schema';

/* Tier 3: hot current-state Document (standing preferences / current state). */

// Keep the .ts extension so node --experimental-strip-types (node:test) can
// resolve this relative import; SvelteKit/Vite and tsc allow it too.
import type { MemoryItem } from './memory-list.ts';
import { upsertMemoryItem } from './memory-list.ts';

export type { MemoryItem } from './memory-list.ts';
export type MemoryState = { items: MemoryItem[] };

/** Lean session-scoped Pi Durable Document; raw history remains the source of truth. */
export const MemoryDoc = defineDoc<MemoryState>({
  kind: 'agent.memory',
  version: 1,
  scope: 'session',
  initial: () => ({ items: [] }),
  checkpointWhen: (_value, _ops, info) => info.deltasSinceBase >= 50
});

export function renderMemory(state: Readonly<MemoryState> | undefined): string | undefined {
  if (!state?.items.length) return undefined;
  return state.items.map((item) => `- [${item.id}] ${item.text}`).join('\n');
}

/* Tier 2: SQLite FTS5 index over the immutable Tier 1 entries() log. */

export const HISTORY_INDEX_REUSE_MS = 30_000;

type HistoryIndexState = {
  inFlight?: Promise<void>;
  completedAt?: number;
};

let historyDb: DatabaseSync | undefined;
let historyDbPath: string | undefined;
let historyIndexState: { path: string; state: HistoryIndexState } | undefined;

function historyDbFile(dataDir: string): string {
  return join(dataDir, 'history.sqlite');
}

function getHistoryDb(dataDir: string): DatabaseSync {
  mkdirSync(dataDir, { recursive: true });
  const path = historyDbFile(dataDir);
  if (historyDb && historyDbPath === path) return historyDb;
  historyDb?.close();
  const db = new DatabaseSync(path);
  db.exec(`
    PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL;
    CREATE TABLE IF NOT EXISTS indexed_entries (
      conversation_id INTEGER NOT NULL, entry_id INTEGER NOT NULL,
      PRIMARY KEY (conversation_id, entry_id)
    );
    CREATE VIRTUAL TABLE IF NOT EXISTS history_fts USING fts5(
      content, conversation_id UNINDEXED, entry_id UNINDEXED,
      role UNINDEXED, timestamp UNINDEXED, tokenize = 'porter unicode61'
    );
  `);
  historyDb = db;
  historyDbPath = path;
  return db;
}

/** Close the history FTS database and clear single-flight state. Called from harness shutdown; safe to call repeatedly. */
export function closeHistoryDb(): void {
  const db = historyDb;
  historyDb = undefined;
  historyDbPath = undefined;
  historyIndexState = undefined;
  db?.close();
}

function contentText(content: unknown): string {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.map((part) => {
    if (!part || typeof part !== 'object') return '';
    const block = part as Record<string, unknown>;
    if (block.type === 'text' || block.type === 'thinking') return String(block.text ?? block.thinking ?? '');
    if (block.type === 'toolCall') return `[tool ${String(block.name)}] ${JSON.stringify(block.arguments ?? {})}`;
    if (block.type === 'image') return '[image]';
    return '';
  }).filter(Boolean).join('\n');
}

function entryDocument(entry: EntryRecord): { text: string; role: string; timestamp: number } | undefined {
  if (entry.kind === 'pi.system') return undefined; // Prompt snapshots are noise.
  const message = entry.model?.[0];
  if (!message) return undefined;
  let text = contentText((message as { content?: unknown }).content);
  if (message.role === 'toolResult') text = `[tool result: ${message.toolName}] ${text}`;
  if (!text.trim()) return undefined;
  const ts = (message as { timestamp?: unknown }).timestamp;
  return { text, role: message.role, timestamp: typeof ts === 'number' ? ts : 0 };
}

async function allConversations(harness: Harness, context: Context): Promise<ConversationRecord[]> {
  const records: ConversationRecord[] = [];
  let cursor: Cursor | undefined;
  for (;;) {
    const page = await harness.commit((tx) => tx.scanConversations({ order: 'ascending' }, 256, cursor), context);
    records.push(...page.items);
    if (!page.next) break;
    cursor = page.next;
  }
  return records;
}

/** Copy new immutable entries into the FTS index (separate SQLite file). */
async function indexNewEntries(harness: Harness, db: DatabaseSync, context: Context): Promise<void> {
  const selectMax = db.prepare('SELECT MAX(entry_id) AS max FROM indexed_entries WHERE conversation_id = ?');
  const insertMeta = db.prepare('INSERT OR IGNORE INTO indexed_entries (conversation_id, entry_id) VALUES (?, ?)');
  const insertFts = db.prepare(
    'INSERT INTO history_fts (content, conversation_id, entry_id, role, timestamp) VALUES (?, ?, ?, ?, ?)'
  );
  for (const record of await allConversations(harness, context)) {
    const row = selectMax.get(record.id) as { max: number | null } | undefined;
    const minEntryId = row?.max != null ? ((row.max + 1) as EntryId) : undefined;
    const conversation = await harness.conversation(record.id, context);
    if (!conversation) continue;
    let cursor: Cursor | undefined;
    for (;;) {
      const page = await conversation.entries(
        { order: 'ascending', ...(minEntryId !== undefined ? { minEntryId } : {}) },
        200,
        cursor,
        context
      );
      if (page.items.length) {
        db.exec('BEGIN');
        try {
          for (const entry of page.items) {
            const inserted = insertMeta.run(record.id, entry.id);
            if (Number(inserted.changes) === 0) continue;
            const doc = entryDocument(entry);
            if (doc) insertFts.run(doc.text, record.id, entry.id, doc.role, doc.timestamp);
          }
          db.exec('COMMIT');
        } catch (error) {
          db.exec('ROLLBACK');
          throw error;
        }
      }
      if (!page.next) break;
      cursor = page.next;
    }
  }
}

function historyIndexStateFor(dbPath: string): HistoryIndexState {
  if (historyIndexState?.path === dbPath) return historyIndexState.state;
  const state: HistoryIndexState = {};
  historyIndexState = { path: dbPath, state };
  return state;
}

async function ensureHistoryIndexed(
  harness: Harness,
  db: DatabaseSync,
  dbPath: string,
  context: Context
): Promise<void> {
  const state = historyIndexStateFor(dbPath);
  if (state.inFlight) return state.inFlight;
  if (state.completedAt !== undefined && Date.now() - state.completedAt < HISTORY_INDEX_REUSE_MS) return;
  const scan = indexNewEntries(harness, db, context).then(
    () => {
      state.completedAt = Date.now();
    },
    (error) => {
      state.completedAt = undefined;
      throw error;
    }
  );
  let tracked: Promise<void> | undefined;
  tracked = scan.finally(() => {
    if (state.inFlight === tracked) state.inFlight = undefined;
  });
  state.inFlight = tracked;
  return tracked;
}

function ftsQuery(query: string): string {
  return (query.match(/[\p{L}\p{N}_]+/gu) ?? [])
    .map((token) => `"${token.replace(/"/g, '""')}"`)
    .join(' AND ');
}

export async function searchHistory(
  harness: Harness,
  dataDir: string,
  args: { query: string; conversationId?: number; since?: string; limit?: number },
  context: Context
): Promise<string> {
  const match = ftsQuery(args.query);
  if (!match) return 'No searchable terms in query.';
  let sinceMs: number | undefined;
  if (args.since) {
    const parsed = Date.parse(args.since);
    if (Number.isNaN(parsed)) throw new Error(`Invalid "since" timestamp: ${args.since}`);
    sinceMs = parsed;
  }
  const limit = Math.min(Math.max(Math.trunc(args.limit ?? 10), 1), 50);
  const db = getHistoryDb(dataDir);
  await ensureHistoryIndexed(harness, db, historyDbFile(dataDir), context);

  let sql = `SELECT conversation_id, entry_id, role, timestamp,
      snippet(history_fts, 0, '[', ']', '…', 12) AS snippet
    FROM history_fts WHERE history_fts MATCH ?`;
  const params: (string | number)[] = [match];
  if (args.conversationId !== undefined) {
    sql += ' AND CAST(conversation_id AS INTEGER) = ?';
    params.push(args.conversationId);
  }
  if (sinceMs !== undefined) {
    sql += ' AND CAST(timestamp AS INTEGER) >= ?';
    params.push(sinceMs);
  }
  sql += ' ORDER BY CAST(timestamp AS INTEGER) DESC LIMIT ?';
  params.push(limit);

  const rows = db.prepare(sql).all(...params) as Array<{
    conversation_id: number; entry_id: number; role: string; timestamp: number; snippet: string;
  }>;
  if (!rows.length) return 'No matching history.';
  return rows.map((r) =>
    `- [${new Date(Number(r.timestamp)).toISOString()}] conversation=${r.conversation_id} entry=${r.entry_id} role=${r.role}\n  ${r.snippet}`
  ).join('\n');
}

/* Tools: remember/forget are side-effecting (default unsafe replay); search_history is read-only. */

export function createMemoryTools(getHarness: () => Harness | undefined, dataDir: string): ToolRegistration[] {
  const remember = defineTool({
    name: 'remember',
    description:
      'Save a durable user profile fact, standing preference, or current-state item in the hot memory document injected every turn (for example preferred name, timezone, languages, communication style, lasting likes/dislikes, volunteered accessibility/dietary/health constraints, ongoing projects or goals). Pass the existing [id] from current_state to correct or update a stored fact. Not for chat logs, one-off requests, or transient state.',
    parameters: obj({
      text: str({ description: 'Durable profile fact, standing preference, or current-state item.' }),
      id: opt(str({ description: 'Existing item id to correct/update, or a short id for a new item.' }))
    }),
    // Default unsafe replay: side effect must not repeat blindly after a crash.
    execute: async (args, api, context) => {
      const text = args.text.trim();
      if (!text) throw new Error('Nothing to remember: text is empty.');
      const now = api.now();
      const requestedId = args.id?.trim() || undefined;
      if (args.id !== undefined && !requestedId) throw new Error('Nothing to remember: id is empty.');
      const id = await api.commit(async (tx) => {
        const memory = await tx.doc(MemoryDoc);
        return upsertMemoryItem(memory.items, {
          text,
          id: requestedId,
          now,
          generateId: () => `mem-${randomUUID().slice(0, 8)}`
        }).id;
      }, context);
      return { output: [{ type: 'text', text: `Remembered [${id}]: ${text}` }] };
    }
  });

  const forget = defineTool({
    name: 'forget',
    description: 'Remove a durable profile fact, standing preference, or current-state item from hot memory by id.',
    parameters: obj({ id: str({ description: 'The id shown in current_state.' }) }),
    // Default unsafe replay: side effect.
    execute: async (args, api, context) => {
      const removed = await api.commit(async (tx) => {
        const memory = await tx.doc(MemoryDoc);
        const index = memory.items.findIndex((item) => item.id === args.id.trim());
        return index === -1 ? undefined : memory.items.splice(index, 1)[0];
      }, context);
      return {
        output: [{ type: 'text', text: removed ? `Forgot [${removed.id}]: ${removed.text}` : `No memory item "${args.id}".` }]
      };
    }
  });

  const search_history = defineTool({
    name: 'search_history',
    description:
      'Search the full immutable history (all conversations, across weeks) with SQLite FTS5. Returns snippets with timestamps, conversation IDs, and entry pointers so you can judge recency and supersession.',
    parameters: obj({
      query: str({ description: 'Keywords to search.' }),
      conversationId: opt(num({ description: 'Limit to one conversation ID.' })),
      since: opt(str({ description: 'Only entries at/after this ISO date/time.' })),
      limit: opt(num({ description: 'Max results (default 10, max 50).' }))
    }),
    // Pure read with a disposable cache: safe to rerun after a crash.
    replay: 'safe',
    execute: async (args, _api, context) => {
      const harness = getHarness();
      if (!harness) throw new Error('Agent harness is not ready yet.');
      return { output: [{ type: 'text', text: await searchHistory(harness, dataDir, args, context) }] };
    }
  });

  return [remember, forget, search_history];
}
