<script lang="ts">
  type WaveMode = 'idle' | 'listening' | 'user' | 'agent' | 'processing' | 'error';

  let {
    mode,
    energy = 0
  }: {
    mode: WaveMode;
    energy?: number;
  } = $props();

  // Distinct silhouettes: thin, lively emerald bars for the user; wider,
  // slower, dark bars for the assistant; quiet low bars/dots otherwise.
  const userShapes = [0.32, 0.55, 0.78, 0.95, 0.72, 1, 0.72, 0.95, 0.78, 0.55, 0.32];
  const agentShapes = [0.5, 0.85, 1, 0.85, 0.5];
  const quietShapes = [0.45, 0.75, 1, 0.75, 0.45];

  const clamped = $derived(Math.min(1, Math.max(0, energy)));
  const userHeights = $derived(userShapes.map((shape) => Math.round(10 + clamped * shape * 104)));
  const agentHeights = $derived(agentShapes.map((shape) => Math.round(14 + clamped * shape * 112)));
</script>

<div
  class="relative flex h-48 w-full max-w-[22rem] items-center justify-center sm:h-56"
  data-mode={mode}
  data-testid="voice-waveform"
  aria-hidden="true"
>
  {#if mode === 'user'}
    <div
      class="wave-glow absolute h-40 w-40 rounded-full bg-emerald-500/15 blur-2xl"
      style={`transform: scale(${0.85 + clamped * 0.5})`}
    ></div>
    <div class="relative flex h-36 items-center gap-1.5 sm:gap-2">
      {#each userHeights as height, i (i)}
        <span
          class="user-bar w-1.5 rounded-full bg-emerald-500 shadow-[0_0_14px_rgba(16,185,129,0.35)] sm:w-2"
          style={`height:${height}px; --i:${i}`}
        ></span>
      {/each}
    </div>
  {:else if mode === 'agent'}
    <div
      class="wave-glow absolute h-44 w-44 rounded-full bg-primary/10 blur-2xl"
      style={`transform: scale(${0.9 + clamped * 0.5})`}
    ></div>
    <div class="relative flex h-36 items-center gap-3.5 sm:gap-4">
      {#each agentHeights as height, i (i)}
        <span
          class="agent-bar w-3 rounded-full bg-primary sm:w-3.5"
          style={`height:${height}px; --i:${i}`}
        ></span>
      {/each}
    </div>
  {:else if mode === 'processing'}
    <div class="flex items-center gap-2.5">
      {#each [0, 1, 2] as i (i)}
        <span class="processing-dot h-2.5 w-2.5 rounded-full bg-muted-foreground/70" style={`--i:${i}`}></span>
      {/each}
    </div>
  {:else if mode === 'listening'}
    <div class="flex h-32 items-center gap-2">
      {#each quietShapes as shape, i (i)}
        <span
          class="listening-bar w-1.5 rounded-full bg-emerald-500/50"
          style={`height:${Math.round(8 + shape * 14)}px; --i:${i}`}
        ></span>
      {/each}
    </div>
  {:else if mode === 'error'}
    <div class="flex h-32 items-center gap-2 opacity-50">
      {#each [0.4, 0.7, 1, 0.7, 0.4] as shape, i (i)}
        <span class="w-1.5 rounded-full bg-muted-foreground" style={`height:${Math.round(6 + shape * 14)}px`}></span>
      {/each}
    </div>
  {:else}
    <div class="flex h-32 items-center gap-2">
      {#each quietShapes as shape, i (i)}
        <span
          class="idle-bar w-1.5 rounded-full bg-foreground/20"
          style={`height:${Math.round(6 + shape * 10)}px; --i:${i}`}
        ></span>
      {/each}
    </div>
  {/if}
</div>

<style>
  .user-bar {
    transform-origin: center;
    transition: height 70ms linear;
    animation: user-bar-pulse 0.52s ease-in-out infinite alternate;
    animation-delay: calc(var(--i) * -0.075s);
  }
  .agent-bar {
    transform-origin: center;
    transition: height 120ms ease-out;
    animation: agent-bar-wave 1.05s ease-in-out infinite;
    animation-delay: calc(var(--i) * -0.16s);
  }
  .processing-dot {
    animation: processing-dot 1.1s ease-in-out infinite;
    animation-delay: calc(var(--i) * 0.16s);
  }
  .listening-bar {
    transform-origin: center;
    animation: listening-bar 2.4s ease-in-out infinite;
    animation-delay: calc(var(--i) * -0.22s);
  }
  .idle-bar {
    transform-origin: center;
    animation: idle-bar 2.8s ease-in-out infinite;
    animation-delay: calc(var(--i) * -0.28s);
  }
  .wave-glow {
    transition: transform 160ms ease-out;
  }

  @keyframes user-bar-pulse {
    0% {
      transform: scaleY(0.55);
    }
    100% {
      transform: scaleY(1.05);
    }
  }
  @keyframes agent-bar-wave {
    0%,
    100% {
      transform: scaleY(0.78);
    }
    50% {
      transform: scaleY(1.06);
    }
  }
  @keyframes processing-dot {
    0%,
    100% {
      opacity: 0.25;
      transform: translateY(0) scale(0.85);
    }
    45% {
      opacity: 1;
      transform: translateY(-4px) scale(1);
    }
  }
  @keyframes listening-bar {
    0%,
    100% {
      transform: scaleY(0.85);
      opacity: 0.75;
    }
    50% {
      transform: scaleY(1.25);
      opacity: 1;
    }
  }
  @keyframes idle-bar {
    0%,
    100% {
      transform: scaleY(0.85);
      opacity: 0.7;
    }
    50% {
      transform: scaleY(1.15);
      opacity: 1;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .user-bar,
    .agent-bar,
    .processing-dot,
    .listening-bar,
    .idle-bar {
      animation: none !important;
      transition: none !important;
      transform: none !important;
    }
    .wave-glow {
      transition: none !important;
    }
  }
</style>
