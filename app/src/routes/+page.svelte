<script lang="ts">
  import { onMount } from 'svelte';
  import {
    ArrowRight,
    AudioLines,
    Bot,
    LogOut,
    MessageSquare
  } from '@lucide/svelte';
  import ThemeToggle from '$lib/components/ThemeToggle.svelte';
  import { Button } from '$lib/components/ui/button';
  import { latestConversation, readStoredConversationId } from '$lib/conversation-selection';
  import type { ConversationSummary } from '$lib/types';

  let health = $state<{ agent: string; model: string } | null>(null);
  let current = $state<ConversationSummary | null>(null);
  let signingOut = $state(false);

  onMount(() => {
    void loadContext();
  });

  async function loadContext() {
    try {
      const response = await fetch('/api/health');
      if (response.ok) health = (await response.json()) as { agent: string; model: string };
    } catch {
      // Header falls back to defaults.
    }
    try {
      const response = await fetch('/api/conversations');
      if (!response.ok) return;
      const data = (await response.json()) as { conversations?: ConversationSummary[] };
      const conversations = Array.isArray(data.conversations) ? data.conversations : [];
      const stored = readStoredConversationId();
      current =
        (stored !== null ? conversations.find((conversation) => conversation.id === stored) : undefined) ??
        latestConversation(conversations);
    } catch {
      // Conversation context is informational only.
    }
  }

  async function logout() {
    if (signingOut) return;
    signingOut = true;
    try {
      await fetch('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.href = '/login';
    }
  }
</script>

<svelte:head>
  <title>{health?.agent ?? 'Agent'} · Blueprint</title>
</svelte:head>

<div class="relative flex min-h-dvh flex-col overflow-hidden bg-background">
  <div
    class="pointer-events-none absolute inset-x-0 top-0 h-[30rem] bg-gradient-to-b from-muted/70 via-muted/20 to-transparent"
    aria-hidden="true"
  ></div>

  <header class="relative z-10 flex items-center justify-between px-5 py-4 sm:px-8">
    <div class="flex min-w-0 items-center gap-2.5">
      <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground">
        <Bot class="h-4 w-4" />
      </div>
      <div class="min-w-0">
        <div class="truncate text-sm font-semibold tracking-tight">{health?.agent ?? 'Assistant'}</div>
        <div class="truncate text-[11px] text-muted-foreground">
          {health?.model ?? 'Durable agent'}
        </div>
      </div>
    </div>
    <div class="flex items-center gap-1.5">
      <ThemeToggle />
      <Button variant="ghost" size="sm" onclick={() => void logout()} disabled={signingOut} aria-label="Sign out">
        <LogOut class="h-3.5 w-3.5" />
        <span class="hidden sm:inline">Sign out</span>
      </Button>
    </div>
  </header>

  <main class="relative z-10 flex flex-1 items-center justify-center px-5 pb-16 pt-4 sm:px-8">
    <div class="w-full max-w-3xl">
      <div class="mb-8 text-center">
        <h1 class="text-3xl font-semibold tracking-tight sm:text-4xl">How would you like to talk?</h1>
        <p class="mx-auto mt-2.5 max-w-lg text-sm leading-relaxed text-muted-foreground">
          Choose a mode. Both use the same conversation, hot memory, and workspace.
        </p>
      </div>

      <div class="grid gap-4 sm:grid-cols-2">
        <a
          href="/chat"
          class="group flex flex-col gap-4 rounded-2xl border bg-card p-6 text-left shadow-sm transition hover:border-foreground/20 hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 motion-safe:hover:-translate-y-0.5"
        >
          <div class="flex items-center justify-between gap-3">
            <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-secondary text-secondary-foreground">
              <MessageSquare class="h-5 w-5" />
            </div>
            <span class="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition group-hover:text-foreground">
              Open Chat
              <ArrowRight class="h-3.5 w-3.5 transition motion-safe:group-hover:translate-x-0.5" />
            </span>
          </div>
          <div>
            <h2 class="text-lg font-semibold tracking-tight">Chat</h2>
            <p class="mt-1 text-sm leading-relaxed text-muted-foreground">
              Type messages and read replies with the full transcript, memory, and artifacts.
            </p>
          </div>
          <div class="mt-auto flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <span class="h-1.5 w-1.5 rounded-full bg-muted-foreground/40"></span>
            Text only
          </div>
        </a>

        <a
          href="/voice"
          onclick={() => {
            try {
              sessionStorage.setItem('voice.greetOnce', '1');
            } catch {
              // Storage may be unavailable; the voice screen still works without a greeting.
            }
          }}
          class="group flex flex-col gap-4 rounded-2xl border bg-card p-6 text-left shadow-sm transition hover:border-foreground/20 hover:shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 motion-safe:hover:-translate-y-0.5"
        >
          <div class="flex items-center justify-between gap-3">
            <div class="flex h-11 w-11 items-center justify-center rounded-xl bg-primary text-primary-foreground">
              <AudioLines class="h-5 w-5" />
            </div>
            <span class="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition group-hover:text-foreground">
              Open Voice
              <ArrowRight class="h-3.5 w-3.5 transition motion-safe:group-hover:translate-x-0.5" />
            </span>
          </div>
          <div>
            <h2 class="text-lg font-semibold tracking-tight">Voice</h2>
            <p class="mt-1 text-sm leading-relaxed text-muted-foreground">
              Speak naturally and hear replies. A minimal, hands-free voice screen.
            </p>
          </div>
          <div class="mt-auto flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <span class="h-1.5 w-1.5 rounded-full bg-emerald-500"></span>
            Voice in · Voice out
          </div>
        </a>
      </div>

      <p class="mt-6 text-center text-xs text-muted-foreground">
        {#if current}
          Shared conversation · <span class="font-medium text-foreground">{current.title}</span>
        {:else}
          A new shared conversation starts when you choose.
        {/if}
      </p>
    </div>
  </main>
</div>
