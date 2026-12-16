<script lang="ts">
  import type { Snippet } from 'svelte';
  import { DropdownMenu as Primitive } from 'bits-ui';
  import { cn } from '$lib/utils';

  let {
    class: className = '',
    disabled = false,
    onSelect,
    children
  }: {
    class?: string;
    disabled?: boolean;
    onSelect?: (event: Event) => void;
    children?: Snippet;
  } = $props();
</script>

<Primitive.Item
  {disabled}
  {onSelect}
  class={cn(
    'relative flex cursor-default select-none items-center gap-2 rounded-md px-2 py-1.5 text-sm outline-none transition-colors data-[highlighted]:bg-accent data-[highlighted]:text-accent-foreground data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
    className
  )}
>
  {@render children?.()}
</Primitive.Item>
