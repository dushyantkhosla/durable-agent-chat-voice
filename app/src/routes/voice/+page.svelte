<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { ArrowLeft, Brain, LoaderCircle, MessageSquare, Mic, RotateCcw } from '@lucide/svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import ThemeToggle from '$lib/components/ThemeToggle.svelte';
  import VoiceWaveform from '$lib/components/VoiceWaveform.svelte';
  import { Badge } from '$lib/components/ui/badge';
  import { Button } from '$lib/components/ui/button';
  import { Dialog } from '$lib/components/ui/dialog';
  import { resolveSelectedConversation } from '$lib/conversation-selection';
  import { cn } from '$lib/utils';
  import { VoiceSession } from '$lib/voice/voice-session.svelte';
  import { renderMarkdownInline } from '$lib/markdown';
  import { buildVoiceAnswerView } from '$lib/voice/reply-display';
  import type { MemoryItem } from '$lib/types';

  type WaveMode = 'idle' | 'listening' | 'user' | 'agent' | 'processing' | 'error';

  // Push-to-talk only: no auto-start and no hands-free listening. The mic is
  // opened on press and closed on release.
  const session = new VoiceSession({ autoStart: false });

  // One-time landing -> Voice greeting flag. The landing Voice card sets it
  // on click; Chat -> Voice navigation never does, so only landing entry
  // greets. A direct ?greet=1 query is also honored.
  const GREET_ONCE_KEY = 'voice.greetOnce';

  // Voice-friendly thought starters, shown only for an empty conversation.
  const STARTERS = ['What can you do?', 'Remember something about me', 'Help me plan my day'];

  let booting = $state(true);
  let bootError = $state('');
  let holding = $state(false);
  let memoryOpen = $state(false);
  let memory = $state<MemoryItem[]>([]);
  let memoryLoading = $state(false);
  let memoryError = $state('');

  function consumeLandingGreeting(): boolean {
    let fromQuery = false;
    let fromLanding = false;
    try {
      fromQuery = new URLSearchParams(window.location.search).get('greet') === '1';
    } catch {
      fromQuery = false;
    }
    try {
      fromLanding = sessionStorage.getItem(GREET_ONCE_KEY) === '1';
      sessionStorage.removeItem(GREET_ONCE_KEY);
    } catch {
      fromLanding = false;
    }
    return fromQuery || fromLanding;
  }

  function canTalk(): boolean {
    return !bootError && !session.fatalError && session.connected;
  }

  function pressTalk() {
    if (holding || memoryOpen || !canTalk()) return;
    holding = true;
    void session.startPushToTalk().then((started) => {
      if (!started) holding = false;
    });
  }

  function releaseTalk() {
    if (!holding) return;
    holding = false;
    session.endPushToTalk();
  }

  function askStarter(text: string) {
    if (!canPress || holding) return;
    session.say(text);
  }

  function shouldIgnoreSpace(target: EventTarget | null): boolean {
    if (memoryOpen) return true;
    const el = target instanceof HTMLElement ? target : null;
    if (!el) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    const control = el.closest('button, a, [role="button"], [role="menuitem"], [role="dialog"]');
    if (!control) return false;
    return !control.hasAttribute('data-talk-button');
  }

  onMount(() => {
    const onPageHide = () => {
      releaseTalk();
      session.destroy();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat) return;
      if (shouldIgnoreSpace(event.target)) return;
      event.preventDefault();
      pressTalk();
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || !holding) return;
      event.preventDefault();
      releaseTalk();
    };
    const onPointerUp = () => releaseTalk();
    const onBlur = () => releaseTalk();
    const onVisibility = () => {
      if (document.visibilityState !== 'visible') releaseTalk();
    };
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerUp);
    window.addEventListener('blur', onBlur);
    document.addEventListener('visibilitychange', onVisibility);
    void bootstrap();
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
      window.removeEventListener('blur', onBlur);
      document.removeEventListener('visibilitychange', onVisibility);
      releaseTalk();
      session.destroy();
    };
  });

  function textOfError(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  async function bootstrap() {
    booting = true;
    bootError = '';
    try {
      const greet = consumeLandingGreeting();
      const selected = await resolveSelectedConversation();
      session.connect(selected.id, { greet });
    } catch (error) {
      bootError = textOfError(error);
    } finally {
      booting = false;
    }
  }

  async function api<T>(url: string, init?: RequestInit): Promise<T> {
    const response = await fetch(url, init);
    const data = (await response.json().catch(() => ({}))) as T & { error?: string };
    if (!response.ok) throw new Error(data.error ?? `Request failed (${response.status})`);
    return data;
  }

  async function refreshMemory() {
    memoryLoading = true;
    memoryError = '';
    try {
      const data = await api<{ items: MemoryItem[] }>('/api/memory');
      memory = Array.isArray(data.items) ? data.items : [];
    } catch (error) {
      memoryError = textOfError(error);
    } finally {
      memoryLoading = false;
    }
  }

  function openMemory() {
    releaseTalk();
    memoryOpen = true;
    void refreshMemory();
  }

  $effect(() => {
    if (session.completedTurns === 0) return;
    void refreshMemory();
  });

  function tapPiece(replyId: string, sentenceId: number | null) {
    if (sentenceId === null) return;
    session.tapSentence(replyId, sentenceId);
  }

  const failed = $derived(Boolean(bootError) || session.status === 'error' || session.fatalError);
  // Only the current message is shown on /voice; full history lives on /chat.
  const latestAnswer = $derived.by(() => {
    for (let i = session.answers.length - 1; i >= 0; i--) {
      const answer = session.answers[i];
      if (!answer?.text) continue;
      const view = buildVoiceAnswerView(answer.text, answer.sentences, answer.activeSentenceId, {
        streaming: !answer.complete
      });
      if (view.sections.length > 0) return { replyId: answer.replyId, view };
    }
    return null;
  });
  let answerEl = $state<HTMLElement | null>(null);
  let seenAnswerReplyId = '';
  $effect(() => {
    const el = answerEl;
    const current = latestAnswer;
    if (!el || !current) return;
    if (seenAnswerReplyId !== current.replyId) {
      seenAnswerReplyId = current.replyId;
      el.scrollTop = el.scrollHeight;
      return;
    }
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
    if (nearBottom) el.scrollTop = el.scrollHeight;
  });
  const canPress = $derived(!failed && !booting && session.connected);
  const userSpeaking = $derived(
    !failed &&
      session.listening &&
      (session.userSpeechActive || session.level >= 6)
  );
  const agentSpeaking = $derived(
    !failed &&
      !holding &&
      !userSpeaking &&
      (session.agentSpeaking || session.status === 'speaking')
  );

  const waveMode = $derived.by<WaveMode>(() => {
    if (failed) return 'error';
    if (booting && !session.connected) return 'processing';
    if (userSpeaking) return 'user';
    if (agentSpeaking) return 'agent';
    if (holding && (session.starting || session.listening)) return 'listening';
    if (
      session.status === 'thinking' ||
      session.status === 'working' ||
      session.status === 'transcribing' ||
      session.status === 'connecting' ||
      session.starting
    ) {
      return 'processing';
    }
    if (session.listening) return 'listening';
    return 'idle';
  });

  const energy = $derived.by(() => {
    if (waveMode === 'user') {
      return Math.min(1, Math.max(session.level / 45, session.userSpeechActive ? 0.35 : 0));
    }
    if (waveMode === 'agent') {
      return Math.min(1, Math.max(session.agentLevel / 45, session.agentSpeaking ? 0.18 : 0.12));
    }
    return 0;
  });

  const caption = $derived.by(() => {
    if (failed) return 'Voice unavailable';
    if (booting && !session.connected) return 'Connecting…';
    if (userSpeaking) return 'You';
    if (agentSpeaking) return 'Assistant';
    if (holding && !session.listening) return 'Starting microphone…';
    if (session.starting) return 'Starting microphone…';
    switch (session.status) {
      case 'connecting':
        return 'Connecting…';
      case 'transcribing':
        return 'Transcribing…';
      case 'thinking':
        return 'Thinking…';
      case 'working':
        return 'Working…';
      case 'listening':
        return session.listening ? 'Listening…' : 'Hi! How can I help?';
      case 'idle':
        return session.connected ? 'Hi! How can I help?' : 'Voice idle';
      default:
        return 'Hi! How can I help?';
    }
  });

  const sublabel = $derived.by(() => {
    if (failed) return '';
    if (holding) return 'Release to send';
    if (agentSpeaking) return 'Hold the button to interrupt';
    if (userSpeaking) return 'Speaking';
    if (session.needsGesture && canPress) return 'Hold the button to allow audio';
    return '';
  });

  const showStarters = $derived(
    !failed &&
      !booting &&
      canPress &&
      !holding &&
      !agentSpeaking &&
      !userSpeaking &&
      !session.starting &&
      session.status === 'idle' &&
      session.emptyConversation &&
      session.completedTurns === 0 &&
      !session.lastHeard &&
      !session.greetingText
  );

  const alertText = $derived(bootError || session.errorMessage);
  const showRetry = $derived(failed);

  async function retry() {
    if (bootError) {
      await bootstrap();
      return;
    }
    session.retry();
  }
</script>

<svelte:head>
  <title>Voice · Blueprint</title>
</svelte:head>

<div class="relative flex h-dvh flex-col overflow-hidden bg-background">
  <div
    class="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_center,_hsl(var(--muted))_0%,_transparent_65%)] opacity-60"
    aria-hidden="true"
  ></div>

  <header class="relative z-10 flex items-center justify-between p-4 sm:p-6">
    <a
      href="/"
      class="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-muted-foreground transition hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      aria-label="Back to home"
    >
      <ArrowLeft class="h-4 w-4" aria-hidden="true" /> Home
    </a>
    <div class="flex items-center gap-2">
      <ThemeToggle />
      <Button variant="outline" onclick={() => void goto('/chat')}>
        <MessageSquare class="h-4 w-4" aria-hidden="true" />
        <span>Chat</span>
      </Button>
    </div>
  </header>

  <main class="relative z-10 flex min-h-0 flex-1 flex-col items-center px-5 pb-6 sm:px-8">
    <!-- Controls stay pinned at the top; only the answer below scrolls. -->
    <div class="flex w-full max-w-xl shrink-0 flex-col items-center text-center">
      <VoiceWaveform mode={waveMode} {energy} />

      <h1 class="mt-1 text-lg font-semibold tracking-tight sm:text-xl" aria-live="polite">{caption}</h1>
      {#if session.greetingText}
        <p class="mt-1 max-w-sm text-xs italic leading-relaxed text-muted-foreground" aria-live="polite">
          {session.greetingText}
        </p>
      {/if}
      {#if sublabel}
        <p class="mt-1 text-xs text-muted-foreground">{sublabel}</p>
      {/if}

      {#if session.continuationAvailable || agentSpeaking}
        <div class="mt-3 flex items-center justify-center gap-2">
          {#if agentSpeaking && !session.paused}
            <Button variant="outline" size="sm" onclick={() => session.pausePlayback()}>
              Pause
            </Button>
          {/if}
          {#if session.continuationAvailable}
            <Button variant="outline" size="sm" onclick={() => session.continuePlayback()}>
              Continue
            </Button>
          {/if}
        </div>
      {/if}

      <button
        type="button"
        data-talk-button
        class={cn(
          'mt-4 inline-flex min-h-14 min-w-48 touch-none select-none items-center justify-center gap-2 rounded-full px-8 py-2.5 text-sm font-medium shadow-sm transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50',
          holding
            ? 'scale-[0.98] bg-emerald-500 text-white shadow-emerald-500/25'
            : 'bg-primary text-primary-foreground hover:bg-primary/90'
        )}
        disabled={!canPress}
        aria-label={holding ? 'Release to send' : 'Hold to talk'}
        onpointerdown={(event) => {
          if (event.pointerType === 'mouse' && event.button !== 0) return;
          event.preventDefault();
          try {
            (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
          } catch {
            // Window-level pointerup still releases the hold.
          }
          pressTalk();
        }}
        onpointerup={(event) => {
          event.preventDefault();
          releaseTalk();
        }}
        onpointercancel={() => releaseTalk()}
        oncontextmenu={(event) => event.preventDefault()}
      >
        <Mic class="h-4 w-4 shrink-0" aria-hidden="true" />
        <span class="flex flex-col items-center leading-tight">
          <span>{holding ? 'Release to send' : 'Hold to talk'}</span>
          {#if !holding}
            <span class="mt-0.5 text-[11px] font-normal text-primary-foreground/65">or hold down Space</span>
          {/if}
        </span>
      </button>

      {#if showStarters}
        <div class="mt-5 flex flex-wrap justify-center gap-2">
          {#each STARTERS as starter (starter)}
            <button
              type="button"
              class="rounded-full border bg-background/70 px-3.5 py-1.5 text-xs text-muted-foreground shadow-sm backdrop-blur transition hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              onclick={() => askStarter(starter)}
            >
              {starter}
            </button>
          {/each}
        </div>
      {/if}

      {#if alertText}
        <p
          class="mt-4 max-w-sm rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-2 text-xs leading-relaxed text-destructive"
          role="alert"
        >
          {alertText}
        </p>
      {/if}
      {#if session.bridgeWarning}
        <p class="mt-2 max-w-sm text-[11px] leading-relaxed text-amber-700 dark:text-amber-400">
          {session.bridgeWarning}
        </p>
      {/if}
      {#if showRetry}
        <Button
          variant="outline"
          size="sm"
          class="mt-4"
          onclick={() => void retry()}
          disabled={booting && !bootError}
        >
          {#if booting && !bootError}
            <LoaderCircle class="h-3.5 w-3.5 animate-spin" />
          {:else}
            <RotateCcw class="h-3.5 w-3.5" />
          {/if}
          Try again
        </Button>
      {/if}

      <Button
        variant="outline"
        size="lg"
        class="mt-4 rounded-full border bg-background/80 px-5 shadow-sm backdrop-blur transition hover:bg-accent"
        onclick={openMemory}
      >
        <Brain class="h-4 w-4" aria-hidden="true" />
        <span>What I've learnt about you</span>
      </Button>
    </div>

    {#if latestAnswer}
      <section
        bind:this={answerEl}
        class="scroll-thin mt-5 min-h-0 w-full max-w-xl flex-1 overflow-auto rounded-xl border bg-background/70 px-4 py-3 text-left text-sm shadow-sm backdrop-blur"
        aria-label="Written answer"
      >
        {#each latestAnswer.view.sections as section (section.section)}
          {@const tappable = section.pieces.some((piece) => piece.sentenceId !== null)}
          {#if tappable}
            <div
              class={cn(
                'whitespace-pre-wrap leading-relaxed',
                section.section === 'gist' ? 'font-medium text-foreground' : 'mt-2 text-muted-foreground'
              )}
            >
              {#each section.pieces as piece, index (index)}
                {#if piece.sentenceId !== null}
                  <span
                    role="button"
                    tabindex="0"
                    data-sentence-id={piece.sentenceId}
                    class={cn(
                      'cursor-pointer rounded hover:bg-muted/60',
                      piece.active && 'bg-primary/15 px-0.5 font-medium text-foreground'
                    )}
                    onclick={() => tapPiece(latestAnswer.replyId, piece.sentenceId)}
                    onkeydown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        tapPiece(latestAnswer.replyId, piece.sentenceId);
                      }
                    }}>{@html renderMarkdownInline(piece.text)}</span
                  >
                {:else}
                  <span>{@html renderMarkdownInline(piece.text)}</span>
                {/if}
              {/each}
            </div>
          {:else}
            <div
              class={cn(
                section.section === 'gist' ? 'font-medium text-foreground' : 'mt-2 text-muted-foreground'
              )}
            >
              <Markdown content={section.pieces.map((piece) => piece.text).join('')} />
            </div>
          {/if}
        {/each}
      </section>
    {/if}
  </main>

  <Dialog
    bind:open={memoryOpen}
    title="What I've learnt about you"
    description="Durable facts the agent saves automatically and uses in every conversation."
  >
    <div class="min-h-32">
      {#if memoryLoading && memory.length === 0}
        <div class="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
          <LoaderCircle class="h-4 w-4 animate-spin" /> Loading…
        </div>
      {:else if memoryError && memory.length === 0}
        <div class="space-y-3 py-6 text-center">
          <p class="text-sm text-destructive">{memoryError}</p>
          <Button variant="outline" size="sm" onclick={() => void refreshMemory()}>Try again</Button>
        </div>
      {:else if memory.length === 0}
        <p class="rounded-lg border border-dashed px-4 py-8 text-center text-sm leading-relaxed text-muted-foreground">
          Nothing remembered yet. As you talk, the agent automatically saves durable facts and preferences it
          learns.
        </p>
      {:else}
        {#if memoryError}
          <p class="mb-2 text-xs text-destructive">{memoryError}</p>
        {/if}
        <ul class="scroll-thin max-h-72 space-y-1.5 overflow-auto pr-1">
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
  </Dialog>
</div>
