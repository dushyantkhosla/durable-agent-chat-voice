<script lang="ts">
  import type { Snippet } from 'svelte';
  import { cn } from '$lib/utils';

  type Variant = 'default' | 'secondary' | 'outline' | 'destructive';
  let { variant = 'default', class: className = '', children }: {
    variant?: Variant;
    class?: string;
    children?: Snippet;
  } = $props();

  const variants: Record<Variant, string> = {
    default: 'border-transparent bg-primary text-primary-foreground',
    secondary: 'border-transparent bg-secondary text-secondary-foreground',
    outline: 'text-foreground',
    destructive: 'border-transparent bg-destructive text-destructive-foreground'
  };
</script>

<span class={cn('inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium', variants[variant], className)}>
  {@render children?.()}
</span>
