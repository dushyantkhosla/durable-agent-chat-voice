<script lang="ts">
  import type { Snippet } from 'svelte';
  import { DropdownMenu as Primitive } from 'bits-ui';

  let { children }: { children?: Snippet } = $props();
</script>

<Primitive.Root>{@render children?.()}</Primitive.Root>
