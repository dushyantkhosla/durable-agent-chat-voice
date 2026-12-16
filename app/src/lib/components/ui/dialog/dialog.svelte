<script lang="ts">
  import type { Snippet } from 'svelte';
  import { Dialog as DialogPrimitive } from 'bits-ui';
  import { X } from '@lucide/svelte';
  import { cn } from '$lib/utils';

  let {
    open = $bindable(false),
    title,
    description,
    class: className = '',
    children
  }: {
    open?: boolean;
    title?: string;
    description?: string;
    class?: string;
    children?: Snippet;
  } = $props();
</script>

<DialogPrimitive.Root bind:open>
  <DialogPrimitive.Portal>
    <DialogPrimitive.Overlay class="fixed inset-0 z-50 bg-black/55 backdrop-blur-[1px]" />
    <DialogPrimitive.Content
      class={cn(
        'fixed left-1/2 top-1/2 z-50 max-h-[85vh] w-[calc(100vw-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-xl border bg-background p-6 shadow-xl outline-none',
        className
      )}
    >
      {#if title}
        <DialogPrimitive.Title class="pr-8 text-lg font-semibold tracking-tight">{title}</DialogPrimitive.Title>
      {/if}
      {#if description}
        <DialogPrimitive.Description class="mt-1 text-sm text-muted-foreground">{description}</DialogPrimitive.Description>
      {/if}
      <div class="mt-4">{@render children?.()}</div>
      <DialogPrimitive.Close
        class="absolute right-4 top-4 rounded-md p-1 text-muted-foreground opacity-80 transition hover:bg-accent hover:opacity-100"
        aria-label="Close"
      >
        <X class="h-4 w-4" />
      </DialogPrimitive.Close>
    </DialogPrimitive.Content>
  </DialogPrimitive.Portal>
</DialogPrimitive.Root>
