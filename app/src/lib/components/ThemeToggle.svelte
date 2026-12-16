<script lang="ts">
  import { Check, Monitor, Moon, Sun } from '@lucide/svelte';
  import { Button } from '$lib/components/ui/button';
  import {
    DropdownMenu,
    DropdownMenuContent,
    DropdownMenuItem,
    DropdownMenuTrigger
  } from '$lib/components/ui/dropdown-menu';
  import { cn } from '$lib/utils';
  import { theme, type ThemePreference } from '$lib/theme.svelte';

  let { class: className = '' }: { class?: string } = $props();

  const options: Array<{ value: ThemePreference; label: string; icon: typeof Sun }> = [
    { value: 'light', label: 'Light', icon: Sun },
    { value: 'dark', label: 'Dark', icon: Moon },
    { value: 'system', label: 'System', icon: Monitor }
  ];

  const ActiveIcon = $derived(
    options.find((option) => option.value === theme.preference)?.icon ?? Monitor
  );
</script>

<DropdownMenu>
  <DropdownMenuTrigger
    class={cn(
      'inline-flex h-8 w-8 items-center justify-center rounded-md border bg-background transition hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
      className
    )}
    ariaLabel="Theme"
  >
    <ActiveIcon class="h-4 w-4" aria-hidden="true" />
  </DropdownMenuTrigger>
  <DropdownMenuContent align="end">
    {#each options as option (option.value)}
      <DropdownMenuItem onSelect={() => theme.setPreference(option.value)}>
        <option.icon class="h-4 w-4" aria-hidden="true" />
        <span class="flex-1">{option.label}</span>
        {#if theme.preference === option.value}
          <Check class="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
        {/if}
      </DropdownMenuItem>
    {/each}
  </DropdownMenuContent>
</DropdownMenu>
