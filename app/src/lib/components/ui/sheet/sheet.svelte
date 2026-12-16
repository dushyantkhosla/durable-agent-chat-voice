<script lang="ts">
  import type { Snippet } from 'svelte';
  import { Dialog as DialogPrimitive } from 'bits-ui';
  import { X } from '@lucide/svelte';
  import { cn } from '$lib/utils';

  let {
    open = $bindable(false),
    side = 'right',
    title,
    class: className = '',
    children
  }: {
    open?: boolean;
    side?: 'left' | 'right';
    title: string;
    class?: string;
    children?: Snippet;
  } = $props();
</script>

<DialogPrimitive.Root bind:open>
  <DialogPrimitive.Portal>
    <DialogPrimitive.Overlay class="fixed inset-0 z-50 bg-black/55 backdrop-blur-[1px]" />
    <DialogPrimitive.Content
      class={cn(
        'fixed top-0 z-50 flex h-full w-[88vw] max-w-md flex-col border bg-background shadow-xl outline-none',
        side === 'right' ? 'right-0 border-l' : 'left-0 border-r',
        className
      )}
    >
      <div class="flex items-center justify-between border-b px-4 py-3">
        <DialogPrimitive.Title class="text-sm font-semibold">{title}</DialogPrimitive.Title>
        <DialogPrimitive.Close class="rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-foreground" aria-label="Close">
          <X class="h-4 w-4" />
        </DialogPrimitive.Close>
      </div>
      <div class="min-h-0 flex-1 overflow-hidden">{@render children?.()}</div>
    </DialogPrimitive.Content>
  </DialogPrimitive.Portal>
</DialogPrimitive.Root>
