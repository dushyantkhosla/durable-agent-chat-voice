<script lang="ts">
  import { goto } from '$app/navigation';
  import { Bot, LoaderCircle } from '@lucide/svelte';
  import ThemeToggle from '$lib/components/ThemeToggle.svelte';
  import { Button } from '$lib/components/ui/button';
  import { Input } from '$lib/components/ui/input';

  let token = $state('');
  let error = $state('');
  let submitting = $state(false);

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    if (!token.trim() || submitting) return;
    error = '';
    submitting = true;
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ token: token.trim() })
      });
      if (!response.ok) {
        const data = (await response.json().catch(() => ({}))) as { error?: string };
        error = data.error ?? 'Authentication failed';
        return;
      }
      const params = new URLSearchParams(window.location.search);
      const next = params.get('next');
      await goto(next && next.startsWith('/') ? next : '/', { replaceState: true });
    } catch {
      error = 'Network error — is the agent server running?';
    } finally {
      submitting = false;
    }
  }
</script>

<svelte:head>
  <title>Sign in · Agent Blueprint</title>
</svelte:head>

<div class="relative flex min-h-full items-center justify-center bg-gradient-to-b from-background to-muted/50 p-4">
  <div class="absolute right-4 top-4">
    <ThemeToggle />
  </div>
  <div class="w-full max-w-sm rounded-2xl border bg-card p-7 shadow-sm">
    <div class="mb-6 flex items-center gap-3">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-primary text-primary-foreground">
        <Bot class="h-5 w-5" />
      </div>
      <div>
        <h1 class="text-lg font-semibold tracking-tight">Agent Blueprint</h1>
        <p class="text-xs text-muted-foreground">Enter your access token to continue</p>
      </div>
    </div>

    <form onsubmit={submit} class="space-y-4">
      <div class="space-y-1.5">
        <label for="token" class="text-sm font-medium">Access token</label>
        <Input
          id="token"
          type="password"
          bind:value={token}
          placeholder="PWA_AUTH_TOKEN"
          autocomplete="current-password"
          autofocus
        />
      </div>
      {#if error}
        <p class="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>
      {/if}
      <Button type="submit" class="w-full" disabled={submitting || !token.trim()}>
        {#if submitting}
          <LoaderCircle class="h-4 w-4 animate-spin" /> Signing in…
        {:else}
          Continue
        {/if}
      </Button>
    </form>
    <p class="mt-5 text-[11px] leading-relaxed text-muted-foreground">
      The token is set with <code class="rounded bg-muted px-1 py-0.5">PWA_AUTH_TOKEN</code> in your
      <code class="rounded bg-muted px-1 py-0.5">.env</code>. The browser keeps an httpOnly session cookie.
    </p>
  </div>
</div>
