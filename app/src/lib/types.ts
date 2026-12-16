export type ContentBlock = {
  type: string;
  text?: string;
  thinking?: string;
  name?: string;
  arguments?: unknown;
};

export type Message = {
  role: 'user' | 'assistant' | 'toolResult' | 'system';
  content?: string | ContentBlock[];
  timestamp?: number;
  toolName?: string;
  isError?: boolean;
  errorMessage?: string;
  model?: string;
  provider?: string;
  stopReason?: string;
};

export type EntryRecord = {
  id: number;
  conversationId: number;
  kind: string;
  model?: Message[];
  data?: unknown;
  head?: number;
  byTaskId?: number;
};

export type ConversationView = {
  conversation: { id: number; parent?: { conversationId: number; at: number } };
  entries: EntryRecord[];
  before?: number;
  docs: Record<string, any>;
};

export type ConversationSummary = {
  id: number;
  title: string;
  updatedAt: number;
  parentId?: number;
};

export type MemoryItem = {
  id: string;
  text: string;
  updatedAt: number;
};

export type ArtifactInfo = {
  path: string;
  name: string;
  size: number;
  modifiedAt: number;
};
