<script lang="ts">
  import type { Snippet } from 'svelte';
  import { DropdownMenu as Primitive } from 'bits-ui';
  import { cn } from '$lib/utils';

  let {
    class: className = '',
    align = 'end',
    sideOffset = 6,
    children
  }: {
    class?: string;
    align?: 'start' | 'center' | 'end';
    sideOffset?: number;
    children?: Snippet;
  } = $props();
</script>

<Primitive.Portal>
  <Primitive.Content
    {align}
    {sideOffset}
    class={cn(
      'z-50 min-w-[11rem] overflow-hidden rounded-lg border bg-popover p-1 text-popover-foreground shadow-lg outline-none',
      className
    )}
  >
    {@render children?.()}
  </Primitive.Content>
</Primitive.Portal>
