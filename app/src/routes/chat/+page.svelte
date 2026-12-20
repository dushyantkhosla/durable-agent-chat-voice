<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import {
    AudioLines,
    Bot,
    Brain,
    Check,
    ChevronDown,
    Download,
    Eye,
    EyeOff,
    FileText,
    GitFork,
    LoaderCircle,
    LogOut,
    Menu,
    Monitor,
    Moon,
    Plus,
    RefreshCw,
    Send,
    Sparkles,
    Square,
    Sun,
    User
  } from '@lucide/svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { Badge } from '$lib/components/ui/badge';
  import { Button } from '$lib/components/ui/button';
  import { Dialog } from '$lib/components/ui/dialog';
  import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuItem,
    DropdownMenuSeparator,
    DropdownMenuTrigger
  } from '$lib/components/ui/dropdown-menu';
  import { ScrollArea } from '$lib/components/ui/scroll-area';
  import { Separator } from '$lib/components/ui/separator';
  import { Sheet } from '$lib/components/ui/sheet';
  import { Textarea } from '$lib/components/ui/textarea';
  import { cn, formatBytes, formatTime } from '$lib/utils';
  import { blocks, messageText, userMessageText } from '$lib/chat-messages';
  import { splitVoiceReply } from '$lib/voice-reply';
  import {
    VOICE_CONTINUATION_KIND,
    voiceContinuationEntryText
  } from '$lib/voice/continuation-entry';
  import { theme, type ThemePreference } from '$lib/theme.svelte';
  import type {
    ArtifactInfo,
    ContentBlock,
    ConversationSummary,
    ConversationView,
    EntryRecord,
    MemoryItem,
    Message
  } from '$lib/types';

  type LiveState = {
    run?: unknown;
    generation?: { attempt?: number; message?: Message; retry?: { error?: string; at?: number } };
    tools?: Array<{
      callId: string;
      name: string;
      status: string;
      output?: string;
      droppedBytes?: number;
      details?: unknown;
    }>;
    nestedTools?: Array<{ callId: string; name: string; status: string }>;
    compactions?: Array<{ trigger: string; attempt: number; blocking?: boolean }>;
    compactionFailure?: { trigger: string; error: string };
    runFailure?: { reason: string; detail?: string };
  };

  type InboxItem = {
    id: number;
    mode: 'steer' | 'followUp' | 'write';
    content?: unknown;
  };

  let conversations = $state<ConversationSummary[]>([]);
  let selectedId = $state<number | null>(null);
  let view = $state<ConversationView | null>(null);
  let memory = $state<MemoryItem[]>([]);
  let health = $state<{ agent: string; model: string } | null>(null);
  let artifacts = $state<ArtifactInfo[]>([]);
  let loading = $state(true);
  let sending = $state(false);
  let errorMessage = $state('');
  let streamError = $state('');
  let draft = $state('');
  let queueMode = $state<'followUp' | 'steer'>('followUp');
  let sidebarOpen = $state(false);
  let artifactsOpen = $state(false);
  let artifactsLoading = $state(false);
  let memoryOpen = $state(false);
  // Tool calls, results, and reasoning are noise for most turns: hidden by
  // default, toggleable (and persisted) from the header dropdown.
  const SHOW_TOOL_DETAILS_KEY = 'agent.chat.showToolDetails';
  let showToolDetails = $state(false);

  function toggleToolDetails() {
    showToolDetails = !showToolDetails;
    try {
      localStorage.setItem(SHOW_TOOL_DETAILS_KEY, showToolDetails ? '1' : '0');
    } catch {
      // Storage unavailable; choice still applies for this session.
    }
  }

  let eventSource: EventSource | null = null;

  const themeOptions: Array<{ value: ThemePreference; label: string; icon: typeof Sun }> = [
    { value: 'light', label: 'Light', icon: Sun },
    { value: 'dark', label: 'Dark', icon: Moon },
    { value: 'system', label: 'System', icon: Monitor }
  ];
  let messagesEl: HTMLDivElement | undefined = $state();
  let wasBusy = false;

  const selectedSummary = $derived(conversations.find((c) => c.id === selectedId) ?? null);
  const entries = $derived(view?.entries ?? []);
  const live = $derived((view?.docs?.['pi.live'] ?? {}) as LiveState);
  const busy = $derived(Boolean(live.run));
  const liveMessage = $derived((live.generation?.message ?? null) as Message | null);
  const liveTools = $derived(Array.isArray(live.tools) ? live.tools : []);
  const compactions = $derived(Array.isArray(live.compactions) ? live.compactions : []);
  const compactionFailure = $derived(live.compactionFailure ?? null);
  const runFailure = $derived(live.runFailure ?? null);
  const inboxItems = $derived(
    Array.isArray((view?.docs?.['pi.inbox'] as { items?: unknown } | undefined)?.items)
      ? ((view!.docs['pi.inbox'].items as InboxItem[]) ?? [])
      : []
  );
  const visibleEntries = $derived(entries.filter((entry) => entry.kind !== 'pi.system'));

  $effect(() => {
    // Track streaming updates and keep the message pane pinned to the bottom.
    view?.entries.length;
    liveMessage;
    liveTools.length;
    tick().then(() => {
      if (messagesEl) messagesEl.scrollTop = messagesEl.scrollHeight;
    });
  });

  $effect(() => {
    const isBusy = busy;
    if (isBusy !== wasBusy) {
      wasBusy = isBusy;
      if (!isBusy) {
        void refreshConversations();
        void refreshMemory();
      }
    }
  });

  onMount(() => {
    try {
      showToolDetails = localStorage.getItem(SHOW_TOOL_DETAILS_KEY) === '1';
    } catch {
      showToolDetails = false;
    }
    void bootstrap();
    return () => closeStream();
  });

  async function bootstrap() {
    await Promise.all([loadHealth(), refreshConversations(), refreshMemory()]);
    loading = false;
    if (conversations.length === 0) {
      await newConversation();
      return;
    }
    const saved = Number(localStorage.getItem('agent.selectedConversation'));
    const target = conversations.find((c) => c.id === saved) ?? conversations[0];
    selectConversation(target.id);
  }

  async function api<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await fetch(url, init);
    const data = (await response.json().catch(() => ({}))) as T & { error?: string };
    if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
    return data;
  }

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  async function loadHealth() {
    try {
      health = await api<{ agent: string; model: string }>('/api/health');
    } catch {
      // Header falls back to defaults.
    }
  }

  async function refreshConversations() {
    try {
      const data = await api<{ conversations: ConversationSummary[] }>('/api/conversations');
      conversations = data.conversations;
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function refreshMemory() {
    try {
      const data = await api<{ items: MemoryItem[] }>('/api/memory');
      memory = data.items;
    } catch {
      // Non-fatal.
    }
  }

  function closeStream() {
    eventSource?.close();
    eventSource = null;
    streamError = '';
  }

  function connectStream(id: number) {
    closeStream();
    const source = new EventSource(`/api/conversations/${id}/stream`);
    eventSource = source;

    source.addEventListener('snapshot', (event) => {
      if (selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        view = payload.value as ConversationView;
        streamError = '';
      }
    });
    source.addEventListener('update', (event) => {
      if (selectedId !== id) return;
      const payload = parseEvent(event);
      if (payload?.value) {
        view = payload.value as ConversationView;
        streamError = '';
      }
    });
    source.addEventListener('stream_error', (event) => {
      const payload = parseEvent(event);
      streamError = payload?.error ?? 'Stream error';
    });
    source.onerror = () => {
      if (selectedId === id) streamError = 'Connection interrupted — reconnecting…';
    };
  }

  function parseEvent(event: Event): any | null {
    const data = (event as MessageEvent).data;
    if (!data) return null;
    try {
      return JSON.parse(data);
    } catch {
      return null;
    }
  }

  function selectConversation(id: number) {
    selectedId = id;
    view = null;
    streamError = '';
    localStorage.setItem('agent.selectedConversation', String(id));
    connectStream(id);
    sidebarOpen = false;
    void refreshMemory();
  }

  async function newConversation() {
    errorMessage = '';
    try {
      const data = await api<{ id: number }>('/api/conversations', { method: 'POST' });
      await refreshConversations();
      selectConversation(data.id);
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function forkConversation(id: number = selectedId ?? 0) {
    if (!id) return;
    errorMessage = '';
    try {
      const data = await api<{ id: number }>(`/api/conversations/${id}/fork`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({})
      });
      await refreshConversations();
      selectConversation(data.id);
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function sendMessage() {
    const content = draft.trim();
    if (!content || !selectedId || sending) return;
    errorMessage = '';
    sending = true;
    try {
      await api(`/api/conversations/${selectedId}/messages`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          content,
          whenBusy: queueMode,
          requestId: crypto.randomUUID()
        })
      });
      draft = '';
      setTimeout(() => void refreshConversations(), 800);
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      sending = false;
    }
  }

  function onComposerKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      void sendMessage();
    }
  }

  async function abortRun() {
    if (!selectedId) return;
    try {
      await api(`/api/conversations/${selectedId}/abort`, { method: 'POST' });
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function compactNow() {
    if (!selectedId) return;
    errorMessage = '';
    try {
      await api(`/api/conversations/${selectedId}/compact`, { method: 'POST' });
      memoryOpen = false;
    } catch (error) {
      errorMessage = errorText(error);
    }
  }

  async function refreshArtifacts() {
    artifactsLoading = true;
    try {
      const data = await api<{ artifacts: ArtifactInfo[] }>('/api/artifacts');
      artifacts = data.artifacts;
    } catch (error) {
      errorMessage = errorText(error);
    } finally {
      artifactsLoading = false;
    }
  }

  function openArtifacts() {
    artifactsOpen = true;
    void refreshArtifacts();
  }

  function artifactUrl(path: string, inline = false): string {
    const encoded = path.split('/').map(encodeURIComponent).join('/');
    return `/api/artifacts/${encoded}${inline ? '?inline=1' : ''}`;
  }

  async function logout() {
    try {
      await fetch('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.href = '/login';
    }
  }

  function useSuggestion(text: string) {
    draft = text;
  }

  /* ----------------------------- message helpers ---------------------------- */

  function messageThinking(message: Message | undefined): string {
    return blocks(message)
      .filter((block) => block.type === 'thinking')
      .map((block) => block.thinking ?? '')
      .join('\n')
      .trim();
  }

  function toolCalls(message: Message | undefined): ContentBlock[] {
    return blocks(message).filter((block) => block.type === 'toolCall');
  }

  function briefArgs(value: unknown): string {
    if (value === undefined) return '';
    try {
      const text = JSON.stringify(value);
      return text.length > 140 ? `${text.slice(0, 137)}…` : text;
    } catch {
      return '';
    }
  }

  function inboxText(item: InboxItem): string {
    const content = item.content;
    if (typeof content === 'string') return content;
    if (Array.isArray(content)) {
      return content
        .map((part) => (part && typeof part === 'object' && 'text' in part ? String((part as { text: string }).text) : ''))
        .join(' ');
    }
    return typeof content === 'object' && content !== null ? JSON.stringify(content) : '';
  }

  function toolResultText(message: Message | undefined): string {
    return messageText(message) || (message ? JSON.stringify(message) : '');
  }
</script>

<svelte:head>
  <title>{health?.agent ?? 'Agent'} · Blueprint</title>
</svelte:head>

{#snippet sidebar()}
  <div class="flex h-full min-h-0 flex-col">
    <div class="flex items-center gap-2 p-3">
      <Button variant="outline" class="flex-1 justify-start" onclick={() => void newConversation()}>
        <Plus class="h-4 w-4" /> New conversation
      </Button>
    </div>
    <Separator />
    <ScrollArea class="min-h-0 flex-1 p-2">
      {#if conversations.length === 0}
        <p class="px-2 py-6 text-center text-xs text-muted-foreground">No conversations yet.</p>
      {/if}
      <div class="space-y-1">
        {#each conversations as conversation (conversation.id)}
          <div
            class={cn(
              'group flex items-start gap-1 rounded-lg px-2 py-2 transition-colors hover:bg-accent',
              conversation.id === selectedId && 'bg-accent'
            )}
          >
            <button
              type="button"
              class="min-w-0 flex-1 text-left"
              onclick={() => selectConversation(conversation.id)}
            >
              <div class="line-clamp-2 text-sm font-medium leading-snug">{conversation.title}</div>
              <div class="mt-1 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                {#if conversation.parentId}
                  <GitFork class="h-3 w-3" /> Fork ·
                {/if}
                <span>{formatTime(conversation.updatedAt) || 'New'}</span>
              </div>
            </button>
            <DropdownMenu>
              <DropdownMenuTrigger
                class="rounded-md p-1 text-muted-foreground opacity-0 transition hover:bg-background hover:text-foreground group-hover:opacity-100 data-[state=open]:opacity-100"
                ariaLabel="Conversation actions"
              >
                <ChevronDown class="h-4 w-4" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => void forkConversation(conversation.id)}>
                  <GitFork class="h-4 w-4" /> Fork from latest
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        {/each}
      </div>
    </ScrollArea>
    <Separator />
    <div class="space-y-2 p-3">
      <button
        type="button"
        class="flex w-full items-center justify-between rounded-lg border bg-background px-2.5 py-2 text-left text-xs transition hover:bg-accent"
        onclick={() => {
          void refreshMemory();
          memoryOpen = true;
        }}
      >
        <span class="flex items-center gap-2 font-medium"><Brain class="h-3.5 w-3.5" /> Hot memory</span>
        <Badge variant="secondary">{memory.length}</Badge>
      </button>
      {#if compactions.length > 0}
        <div class="flex items-center gap-2 rounded-lg border px-2.5 py-2 text-xs text-muted-foreground">
          <LoaderCircle class="h-3.5 w-3.5 animate-spin" />
          Compacting ({compactions[0].trigger})…
        </div>
      {/if}
      {#if compactionFailure}
        <p class="rounded-lg bg-destructive/10 px-2.5 py-2 text-[11px] text-destructive">
          Compaction failed: {compactionFailure.error}
        </p>
      {/if}
      <button
        type="button"
        class="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs text-muted-foreground transition hover:bg-accent hover:text-foreground"
        onclick={openArtifacts}
      >
        <FileText class="h-3.5 w-3.5" /> Artifacts
      </button>
    </div>
  </div>
{/snippet}

{#snippet assistantMessage(message: Message, streaming: boolean)}
  {@const text = messageText(message)}
  {@const reply = splitVoiceReply(text)}
  {@const thinking = messageThinking(message)}
  {@const calls = toolCalls(message)}
  <div class="min-w-0 space-y-2">
    {#if showToolDetails && thinking}
      <details class="rounded-lg border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
        <summary class="cursor-pointer select-none font-medium">Reasoning</summary>
        <div class="mt-2 whitespace-pre-wrap font-mono text-[11px] leading-relaxed">{thinking}</div>
      </details>
    {/if}
    {#if reply.gist !== null}
      <div
        class={cn(
          'rounded-r-lg border-l-2 border-primary/60 bg-muted/40 px-3 py-2',
          streaming && 'opacity-95'
        )}
      >
        <div class="prose prose-sm max-w-none font-medium dark:prose-invert">
          <Markdown content={reply.gist} />
        </div>
      </div>
      {#if reply.detail}
        <div class={cn('prose prose-sm max-w-none dark:prose-invert', streaming && 'opacity-95')}>
          <Markdown content={reply.detail} />
        </div>
      {/if}
    {:else if reply.detail}
      <div class={cn('prose prose-sm max-w-none dark:prose-invert', streaming && 'opacity-95')}>
        <Markdown content={reply.detail} />
      </div>
    {/if}
    {#if showToolDetails && calls.length > 0}
      <div class="flex flex-wrap gap-1.5">
        {#each calls as call, index (index)}
          <div class="max-w-full rounded-md border bg-muted/50 px-2 py-1 font-mono text-[11px]">
            <span class="font-semibold">{call.name}</span>
            {#if call.arguments !== undefined}
              <span class="text-muted-foreground"> {briefArgs(call.arguments)}</span>
            {/if}
          </div>
        {/each}
      </div>
    {/if}
    {#if message.errorMessage}
      <p class="text-xs text-destructive">{message.errorMessage}</p>
    {/if}
    {#if streaming}
      <div class="flex items-center gap-1.5 text-[11px] text-muted-foreground">
        <LoaderCircle class="h-3 w-3 animate-spin" /> Streaming…
      </div>
    {/if}
    {#if !text && !thinking && calls.length === 0 && !streaming}
      <p class="text-xs italic text-muted-foreground">(empty response)</p>
    {/if}
  </div>
{/snippet}

{#snippet renderEntry(entry: EntryRecord)}
  {@const message = entry.model?.[0]}
  {#if entry.kind === 'pi.compaction'}
    <div class="flex items-center justify-center">
      <Badge variant="outline" class="bg-background">
        <Sparkles class="mr-1 h-3 w-3" /> Context compacted · raw history kept searchable
      </Badge>
    </div>
  {:else if entry.kind === 'pi.reset' || entry.kind === 'pi.system'}
    {#if entry.kind === 'pi.reset'}
      <div class="flex items-center gap-3 text-[11px] uppercase tracking-wide text-muted-foreground">
        <Separator class="flex-1" /> New context <Separator class="flex-1" />
      </div>
    {/if}
  {:else if entry.kind === VOICE_CONTINUATION_KIND}
    <div class="flex justify-end gap-2.5">
      <div class="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground shadow-sm">
        <div class="whitespace-pre-wrap break-words">{voiceContinuationEntryText(entry)}</div>
      </div>
      <div class="mt-0.5 hidden h-7 w-7 shrink-0 items-center justify-center rounded-full bg-secondary text-secondary-foreground sm:flex">
        <User class="h-3.5 w-3.5" />
      </div>
    </div>
  {:else if message?.role === 'user'}
    <div class="flex justify-end gap-2.5">
      <div class="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground shadow-sm">
        <div class="whitespace-pre-wrap break-words">{userMessageText(message)}</div>
      </div>
      <div class="mt-0.5 hidden h-7 w-7 shrink-0 items-center justify-center rounded-full bg-secondary text-secondary-foreground sm:flex">
        <User class="h-3.5 w-3.5" />
      </div>
    </div>
  {:else if message?.role === 'assistant'}
    {#if showToolDetails || messageText(message) || message.errorMessage || (!messageThinking(message) && toolCalls(message).length === 0)}
      <div class="flex gap-2.5">
        <div class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
          <Bot class="h-3.5 w-3.5" />
        </div>
        <div class="min-w-0 max-w-[88%] rounded-2xl rounded-tl-md border bg-card px-4 py-2.5 shadow-sm">
          {@render assistantMessage(message, false)}
        </div>
      </div>
    {/if}
  {:else if message?.role === 'toolResult'}
    {#if showToolDetails || message.isError}
    <div class="ml-9 max-w-[88%]">
      <details class={cn('rounded-lg border bg-muted/30 px-3 py-2 text-xs', message.isError && 'border-destructive/40 bg-destructive/5')}>
        <summary class="flex cursor-pointer select-none items-center gap-2 font-mono text-[11px] text-muted-foreground">
          <span class="font-semibold text-foreground">{message.toolName ?? 'tool'}</span>
          {#if message.isError}
            <Badge variant="destructive">error</Badge>
          {:else}
            <Badge variant="secondary">result</Badge>
          {/if}
        </summary>
        <pre class="scroll-thin mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">{toolResultText(message)}</pre>
      </details>
    </div>
    {/if}
  {:else}
    <div class="rounded-lg border border-dashed px-3 py-2 text-xs text-muted-foreground">
      {entry.kind}
    </div>
  {/if}
{/snippet}

<!-- Mobile navigation sheet -->
<Sheet bind:open={sidebarOpen} side="left" title="Conversations" class="max-w-[18rem]">
  {@render sidebar()}
</Sheet>

<!-- Artifacts drawer -->
<Sheet bind:open={artifactsOpen} side="right" title="Artifacts" class="max-w-lg">
  <div class="flex h-full min-h-0 flex-col">
    <div class="flex items-center justify-between border-b px-4 py-2">
      <p class="text-xs text-muted-foreground">Files written to <code class="rounded bg-muted px-1">/workspace/artifacts</code></p>
      <Button variant="ghost" size="sm" onclick={() => void refreshArtifacts()} disabled={artifactsLoading}>
        <RefreshCw class={cn('h-3.5 w-3.5', artifactsLoading && 'animate-spin')} /> Refresh
      </Button>
    </div>
    <ScrollArea class="min-h-0 flex-1 p-3">
      {#if artifactsLoading && artifacts.length === 0}
        <div class="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
          <LoaderCircle class="h-4 w-4 animate-spin" /> Loading artifacts…
        </div>
      {:else if artifacts.length === 0}
        <div class="py-10 text-center text-sm text-muted-foreground">
          <FileText class="mx-auto mb-2 h-7 w-7 opacity-50" />
          No artifacts yet. Ask the agent to generate a PDF or report.
        </div>
      {:else}
        <ul class="space-y-2">
          {#each artifacts as artifact (artifact.path)}
            <li class="flex items-center gap-3 rounded-lg border bg-card p-3">
              <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-muted">
                <FileText class="h-4 w-4 text-muted-foreground" />
              </div>
              <div class="min-w-0 flex-1">
                <div class="truncate text-sm font-medium">{artifact.name}</div>
                <div class="truncate text-[11px] text-muted-foreground">
                  {artifact.path} · {formatBytes(artifact.size)} · {formatTime(artifact.modifiedAt)}
                </div>
              </div>
              <a
                href={artifactUrl(artifact.path, true)}
                target="_blank"
                rel="noreferrer"
                class="rounded-md p-2 text-muted-foreground transition hover:bg-accent hover:text-foreground"
                title="Open in new tab"
                aria-label={`Open ${artifact.name}`}
              >
                <FileText class="h-4 w-4" />
              </a>
              <a
                href={artifactUrl(artifact.path)}
                download={artifact.name}
                class="rounded-md p-2 text-muted-foreground transition hover:bg-accent hover:text-foreground"
                title="Download"
                aria-label={`Download ${artifact.name}`}
              >
                <Download class="h-4 w-4" />
              </a>
            </li>
          {/each}
        </ul>
      {/if}
    </ScrollArea>
  </div>
</Sheet>

<!-- Memory & context dialog -->
<Dialog bind:open={memoryOpen} title="Memory & context" description="Durable profile facts the agent saves automatically, injected into every turn, plus compaction status.">
  <div class="space-y-4">
    <div>
      <div class="mb-2 flex items-center justify-between">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Hot current state</h3>
        <Badge variant="secondary">{memory.length}/50</Badge>
      </div>
      {#if memory.length === 0}
        <p class="rounded-lg border border-dashed px-3 py-4 text-center text-xs text-muted-foreground">
          Nothing remembered yet. The agent automatically saves durable facts and preferences it learns
          (for example name, timezone, or communication style) with the
          <code class="rounded bg-muted px-1">remember</code> tool — ask it to forget anything you want removed.
        </p>
      {:else}
        <ul class="scroll-thin max-h-64 space-y-1.5 overflow-auto pr-1">
          {#each memory as item (item.id)}
            <li class="rounded-lg border bg-muted/20 px-3 py-2 text-sm">
              <div class="flex items-start gap-2">
                <Badge variant="outline" class="mt-0.5 shrink-0 font-mono text-[10px]">{item.id}</Badge>
                <span class="min-w-0 flex-1 break-words">{item.text}</span>
              </div>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
    <Separator />
    <div class="space-y-2">
      <h3 class="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Compaction</h3>
      {#if compactions.length > 0}
        <p class="text-xs text-muted-foreground">
          Compacting now ({compactions.map((c) => c.trigger).join(', ')}).
        </p>
      {:else if compactionFailure}
        <p class="rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {compactionFailure.error}
        </p>
      {:else}
        <p class="text-xs text-muted-foreground">
          Automatic compaction keeps the live context small. The raw append-only transcript is never deleted and stays searchable with
          <code class="rounded bg-muted px-1">search_history</code>.
        </p>
      {/if}
      <Button variant="outline" size="sm" onclick={() => void compactNow()} disabled={!selectedId || busy}>
        <Sparkles class="h-3.5 w-3.5" /> Compact now
      </Button>
    </div>
  </div>
</Dialog>

<div class="flex h-dvh overflow-hidden bg-background">
  <aside class="hidden w-72 shrink-0 border-r bg-muted/20 md:flex">
    {@render sidebar()}
  </aside>

  <div class="flex min-w-0 flex-1 flex-col">
    <header class="flex h-14 shrink-0 items-center gap-2 border-b px-3">
      <Button variant="ghost" size="icon" class="md:hidden" onclick={() => (sidebarOpen = true)} aria-label="Open conversations">
        <Menu class="h-4 w-4" />
      </Button>
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-2">
          <span class="truncate text-sm font-semibold">{health?.agent ?? 'Assistant'}</span>
          {#if busy}
            <Badge variant="secondary" class="gap-1">
              <LoaderCircle class="h-3 w-3 animate-spin" /> Working
            </Badge>
          {/if}
          {#if compactions.length > 0}
            <Badge variant="outline" class="hidden gap-1 sm:inline-flex">
              <Sparkles class="h-3 w-3" /> Compacting
            </Badge>
          {/if}
        </div>
        <div class="truncate text-[11px] text-muted-foreground">
          {selectedSummary?.title ?? 'New conversation'}
          {#if health?.model}<span class="hidden sm:inline"> · {health.model}</span>{/if}
        </div>
      </div>

      <Button variant="outline" size="sm" class="shrink-0" onclick={() => void goto('/voice')}>
        <AudioLines class="h-3.5 w-3.5" aria-hidden="true" /> Voice
      </Button>
      <Button variant="outline" size="sm" class="hidden sm:inline-flex" onclick={openArtifacts}>
        <FileText class="h-3.5 w-3.5" /> Artifacts
      </Button>
      <Button
        variant="outline"
        size="sm"
        class="hidden sm:inline-flex"
        onclick={() => {
          void refreshMemory();
          memoryOpen = true;
        }}
      >
        <Brain class="h-3.5 w-3.5" /> Memory
        <Badge variant="secondary" class="ml-0.5">{memory.length}</Badge>
      </Button>

      <DropdownMenu>
        <DropdownMenuTrigger
          class="inline-flex h-8 w-8 items-center justify-center rounded-md border bg-background transition hover:bg-accent"
          ariaLabel="More actions"
        >
          <ChevronDown class="h-4 w-4" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => void forkConversation()}>
            <GitFork class="h-4 w-4" /> Fork from latest
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => {
            void refreshMemory();
            memoryOpen = true;
          }}>
            <Brain class="h-4 w-4" /> Memory & context
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={openArtifacts}>
            <FileText class="h-4 w-4" /> Artifacts
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <div class="px-2 py-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Theme</div>
          {#each themeOptions as option (option.value)}
            <DropdownMenuItem onSelect={() => theme.setPreference(option.value)}>
              <option.icon class="h-4 w-4" />
              <span class="flex-1">{option.label}</span>
              {#if theme.preference === option.value}
                <Check class="h-3.5 w-3.5 text-muted-foreground" />
              {/if}
            </DropdownMenuItem>
          {/each}
          <DropdownMenuSeparator />
          {@const ToolDetailsIcon = showToolDetails ? EyeOff : Eye}
          <DropdownMenuItem onSelect={toggleToolDetails}>
            <ToolDetailsIcon class="h-4 w-4" />
            <span class="flex-1">
              {showToolDetails ? 'Hide tool calls & thinking' : 'Show tool calls & thinking'}
            </span>
            {#if showToolDetails}
              <Check class="h-3.5 w-3.5 text-muted-foreground" />
            {/if}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => void logout()}>
            <LogOut class="h-4 w-4" /> Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>

    {#if errorMessage}
      <div class="flex items-center justify-between gap-3 border-b bg-destructive/10 px-4 py-2 text-xs text-destructive">
        <span class="min-w-0 break-words">{errorMessage}</span>
        <button type="button" class="shrink-0 font-medium underline" onclick={() => (errorMessage = '')}>dismiss</button>
      </div>
    {/if}
    {#if streamError}
      <div class="border-b bg-amber-500/10 px-4 py-1.5 text-[11px] text-amber-700 dark:text-amber-400">
        {streamError}
      </div>
    {/if}

    <div bind:this={messagesEl} class="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div class="mx-auto max-w-3xl space-y-5 px-3 py-6 sm:px-5">
        {#if loading}
          <div class="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
            <LoaderCircle class="h-4 w-4 animate-spin" /> Loading workspace…
          </div>
        {:else if !view}
          <div class="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
            <LoaderCircle class="h-4 w-4 animate-spin" /> Connecting to conversation…
          </div>
        {:else}
          {#if view.before}
            <p class="rounded-md bg-muted/50 px-3 py-2 text-center text-[11px] text-muted-foreground">
              Earlier transcript entries are outside the UI window. The agent can still retrieve them with
              <code class="rounded bg-background px-1">search_history</code>.
            </p>
          {/if}

          {#if visibleEntries.length === 0 && !liveMessage && !busy}
            <div class="mx-auto max-w-xl py-10 text-center">
              <div class="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-primary text-primary-foreground">
                <Bot class="h-6 w-6" />
              </div>
              <h2 class="text-xl font-semibold tracking-tight">What should we do?</h2>
              <p class="mt-1.5 text-sm text-muted-foreground">
                A durable agent with tools in <code class="rounded bg-muted px-1">/workspace</code>, persistent memory, and searchable history.
              </p>
              <div class="mt-6 grid gap-2 text-left sm:grid-cols-2">
                <button
                  type="button"
                  class="rounded-xl border bg-card px-3 py-2.5 text-left text-sm transition hover:bg-accent"
                  onclick={() => useSuggestion('List your available skills, scripts, and tools, then explain what you can help me with.')}
                >
                  <span class="font-medium">Inspect capabilities</span>
                  <span class="mt-0.5 block text-xs text-muted-foreground">Skills, scripts, and live tools</span>
                </button>
                <button
                  type="button"
                  class="rounded-xl border bg-card px-3 py-2.5 text-left text-sm transition hover:bg-accent"
                  onclick={() => useSuggestion('Remember that I prefer concise answers with practical examples.')}
                >
                  <span class="font-medium">Set a standing preference</span>
                  <span class="mt-0.5 block text-xs text-muted-foreground">Uses the hot current-state document</span>
                </button>
                <button
                  type="button"
                  class="rounded-xl border bg-card px-3 py-2.5 text-left text-sm transition hover:bg-accent"
                  onclick={() => useSuggestion('Create a reusable script in /workspace/bin that prints a markdown checklist, make it executable, and document it in /workspace/skills/checklist/SKILL.md.')}
                >
                  <span class="font-medium">Extend yourself</span>
                  <span class="mt-0.5 block text-xs text-muted-foreground">Write a script + SKILL.md live</span>
                </button>
                <button
                  type="button"
                  class="rounded-xl border bg-card px-3 py-2.5 text-left text-sm transition hover:bg-accent"
                  onclick={() => useSuggestion('Create a summary report in /workspace/artifacts/report.md and list the artifacts.')}
                >
                  <span class="font-medium">Produce an artifact</span>
                  <span class="mt-0.5 block text-xs text-muted-foreground">File appears in the Artifacts drawer</span>
                </button>
              </div>
            </div>
          {/if}

          {#each visibleEntries as entry (entry.id)}
            {@render renderEntry(entry)}
          {/each}

          {#if showToolDetails && liveTools.length > 0}
            <div class="ml-9 max-w-[88%] rounded-xl border bg-muted/30 p-3">
              <div class="mb-2 flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                <Sparkles class="h-3.5 w-3.5" /> Tool activity
              </div>
              <div class="space-y-2">
                {#each liveTools as tool (tool.callId)}
                  <div class="rounded-lg border bg-background px-2.5 py-2">
                    <div class="flex items-center gap-2 text-xs">
                      {#if tool.status === 'done'}
                        <Check class="h-3.5 w-3.5 text-emerald-600" />
                      {:else}
                        <LoaderCircle class="h-3.5 w-3.5 animate-spin text-muted-foreground" />
                      {/if}
                      <span class="font-mono font-medium">{tool.name}</span>
                      <Badge variant="outline">{tool.status}</Badge>
                    </div>
                    {#if tool.output}
                      <pre class="scroll-thin mt-2 max-h-32 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] text-muted-foreground">{tool.output}</pre>
                    {/if}
                  </div>
                {/each}
              </div>
            </div>
          {/if}

          {#if liveMessage}
            {@const partialText = messageText(liveMessage)}
            {@const partialThinking = messageThinking(liveMessage)}
            {@const partialCalls = toolCalls(liveMessage)}
            {#if partialText || partialThinking || partialCalls.length > 0}
              <div class="flex gap-2.5">
                <div class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
                  <Bot class="h-3.5 w-3.5" />
                </div>
                <div class="min-w-0 max-w-[88%] rounded-2xl rounded-tl-md border bg-card px-4 py-2.5 shadow-sm">
                  {@render assistantMessage(liveMessage, true)}
                </div>
              </div>
            {/if}
          {/if}

          {#if busy && !liveMessage && (liveTools.length === 0 || !showToolDetails)}
            <div class="flex gap-2.5">
              <div class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
                <Bot class="h-3.5 w-3.5" />
              </div>
              <div class="flex items-center gap-2 rounded-2xl rounded-tl-md border bg-card px-4 py-3 text-xs text-muted-foreground shadow-sm">
                <LoaderCircle class="h-3.5 w-3.5 animate-spin" /> Thinking…
              </div>
            </div>
          {/if}

          {#if live.generation?.retry}
            <p class="ml-9 text-xs text-amber-700 dark:text-amber-400">
              Model request failed, retrying: {live.generation.retry.error ?? 'temporary error'}
            </p>
          {/if}

          {#if runFailure}
            <div class="rounded-xl border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm">
              <div class="font-medium text-destructive">Run ended without an answer: {runFailure.reason}</div>
              {#if runFailure.detail}
                <div class="mt-1 break-words text-xs text-muted-foreground">{runFailure.detail}</div>
              {/if}
            </div>
          {/if}
        {/if}
      </div>
    </div>

    <div class="shrink-0 border-t bg-background p-3">
      <div class="mx-auto max-w-3xl">
        {#if inboxItems.length > 0}
          <div class="mb-2 flex flex-wrap items-center gap-1.5">
            <span class="text-[11px] font-medium text-muted-foreground">Queued:</span>
            {#each inboxItems as item (item.id)}
              <Badge variant="outline" class="max-w-[16rem] truncate font-normal">
                {item.mode === 'write' ? 'display update' : `${item.mode}: ${inboxText(item)}`}
              </Badge>
            {/each}
          </div>
        {/if}

        <div class="rounded-xl border bg-background shadow-sm focus-within:ring-2 focus-within:ring-ring/40">
          <Textarea
            bind:value={draft}
            onkeydown={onComposerKeydown}
            placeholder={selectedId ? 'Message your agent… (Enter to send, Shift+Enter for a new line)' : 'Select a conversation…'}
            rows={1}
            class="max-h-48 min-h-[52px] resize-none border-0 bg-transparent px-3.5 py-3 shadow-none focus-visible:ring-0"
            disabled={!selectedId}
          />
          <div class="flex flex-wrap items-center justify-between gap-2 px-2.5 pb-2.5">
            <div class="flex items-center gap-1.5">
              <span class="hidden text-[11px] text-muted-foreground sm:inline">If busy:</span>
              <div class="flex rounded-lg border bg-muted/40 p-0.5 text-[11px]">
                <button
                  type="button"
                  class={cn(
                    'rounded-md px-2 py-1 font-medium transition',
                    queueMode === 'followUp'
                      ? 'bg-background text-foreground shadow-sm'
                      : 'text-muted-foreground hover:text-foreground'
                  )}
                  onclick={() => (queueMode = 'followUp')}
                  title="Queue this message and run it after the current run finishes"
                >
                  Follow-up
                </button>
                <button
                  type="button"
                  class={cn(
                    'rounded-md px-2 py-1 font-medium transition',
                    queueMode === 'steer'
                      ? 'bg-background text-foreground shadow-sm'
                      : 'text-muted-foreground hover:text-foreground'
                  )}
                  onclick={() => (queueMode = 'steer')}
                  title="Inject this message after the current tool round"
                >
                  Steer
                </button>
              </div>
            </div>
            <div class="flex items-center gap-2">
              {#if busy}
                <Button variant="outline" size="sm" onclick={() => void abortRun()}>
                  <Square class="h-3.5 w-3.5" /> Stop
                </Button>
              {/if}
              <Button
                size="sm"
                onclick={() => void sendMessage()}
                disabled={!selectedId || !draft.trim() || sending}
              >
                {#if sending}
                  <LoaderCircle class="h-3.5 w-3.5 animate-spin" />
                {:else}
                  <Send class="h-3.5 w-3.5" />
                {/if}
                Send
              </Button>
            </div>
          </div>
        </div>
        <p class="mt-1.5 text-center text-[10px] text-muted-foreground">
          Pi Durable · single-process SQLite · tools scoped to /workspace · generated files appear in Artifacts
        </p>
      </div>
    </div>
  </div>
</div>
