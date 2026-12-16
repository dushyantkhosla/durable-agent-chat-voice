<script lang="ts">
  import type { Snippet } from 'svelte';
  import { DropdownMenu as Primitive } from 'bits-ui';

  let {
    class: className = '',
    ariaLabel,
    children
  }: {
    class?: string;
    ariaLabel?: string;
    children?: Snippet;
  } = $props();
</script>

<Primitive.Trigger class={className} aria-label={ariaLabel}>{@render children?.()}</Primitive.Trigger>
