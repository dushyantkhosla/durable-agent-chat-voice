import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type {
  Conversation,
  ConversationId,
  ConversationRecord,
  Cursor,
  EntryId
} from '@earendil-works/pi-durable';
import type { AgentRuntime } from './agent/harness';

type ChatMessage = { role?: string; content?: unknown; timestamp?: number };

export type ConversationSummary = {
  id: ConversationId;
  title: string;
  updatedAt: number;
  parentId?: number;
};

export async function createAgentConversation(runtime: AgentRuntime): Promise<Conversation> {
  return runtime.harness.createConversation(
    {
      ownership: { kind: 'ownerless' },
      agent: {
        model: { provider: runtime.modelProvider, modelId: runtime.modelId },
        cwd: runtime.workspaceDir
      }
    },
    BACKGROUND_CONTEXT
  );
}

export async function getConversation(runtime: AgentRuntime, rawId: string): Promise<Conversation | undefined> {
  const id = Number(rawId);
  if (!Number.isSafeInteger(id) || id <= 0) return undefined;
  return runtime.harness.conversation(id as ConversationId, BACKGROUND_CONTEXT);
}

const SCAN_PAGE_SIZE = 200;

type PagedResult<T> = { readonly items: readonly T[]; readonly next?: Cursor };

/** Yield pages from a cursor-paginated scan until the final page. */
async function* pagedPages<T>(
  fetchPage: (cursor: Cursor | undefined) => Promise<PagedResult<T>>
): AsyncGenerator<PagedResult<T>> {
  let cursor: Cursor | undefined;
  for (;;) {
    const page = await fetchPage(cursor);
    yield page;
    if (!page.next) return;
    cursor = page.next;
  }
}

async function allConversationRecords(runtime: AgentRuntime): Promise<ConversationRecord[]> {
  const records: ConversationRecord[] = [];
  for await (const page of pagedPages((cursor) =>
    runtime.harness.commit(
      (tx) => tx.scanConversations({ order: 'descending' }, SCAN_PAGE_SIZE, cursor),
      BACKGROUND_CONTEXT
    )
  )) {
    records.push(...page.items);
  }
  return records;
}

export async function listConversations(runtime: AgentRuntime): Promise<ConversationSummary[]> {
  const summaries: ConversationSummary[] = [];
  for (const record of await allConversationRecords(runtime)) {
    const conversation = await runtime.harness.conversation(record.id, BACKGROUND_CONTEXT);
    if (!conversation) continue;
    const [title, lastPage] = await Promise.all([
      findTitle(conversation),
      conversation.entries({ order: 'descending' }, 1, undefined, BACKGROUND_CONTEXT)
    ]);
    summaries.push({
      id: record.id,
      title,
      updatedAt: lastPage.items[0]?.model?.[0]?.timestamp ?? 0,
      parentId: record.parent?.conversationId
    });
  }
  return summaries.sort((a, b) => b.updatedAt - a.updatedAt || b.id - a.id);
}

const TITLE_PAGE_SIZE = 10;

async function findTitle(conversation: Conversation): Promise<string> {
  for await (const page of pagedPages((cursor) =>
    conversation.entries({ order: 'ascending' }, TITLE_PAGE_SIZE, cursor, BACKGROUND_CONTEXT)
  )) {
    const title = deriveTitle(page.items);
    if (title !== undefined) return title;
  }
  return 'New conversation';
}

function deriveTitle(entries: ReadonlyArray<{ model?: readonly ChatMessage[] }>): string | undefined {
  for (const entry of entries) {
    const message = entry.model?.[0];
    if (message?.role !== 'user') continue;
    const text = messageText(message).replace(/\s+/g, ' ').trim();
    if (text) return text.length > 80 ? `${text.slice(0, 77)}…` : text;
  }
  return undefined;
}

export async function forkAgentConversation(
  runtime: AgentRuntime,
  conversationId: ConversationId,
  at?: EntryId
): Promise<Conversation> {
  const conversation = await runtime.harness.conversation(conversationId, BACKGROUND_CONTEXT);
  if (!conversation) throw new Error('Conversation not found');
  let forkAt = at;
  if (forkAt === undefined) {
    const latest = await conversation.entries({ order: 'descending' }, 1, undefined, BACKGROUND_CONTEXT);
    forkAt = latest.items[0]?.id;
  }
  if (forkAt === undefined) throw new Error('Cannot fork an empty conversation');
  return conversation.fork(forkAt, { ownership: { kind: 'ownerless' } }, BACKGROUND_CONTEXT);
}

function messageText(message: ChatMessage): string {
  if (typeof message.content === 'string') return message.content;
  if (!Array.isArray(message.content)) return '';
  return message.content
    .map((part: unknown) =>
      part && typeof part === 'object' && 'text' in part ? String((part as { text?: unknown }).text ?? '') : ''
    )
    .join(' ');
}
