# Workspace extensions

Drop Pi Durable extension modules here as `*.ts` or `*.js`. Each module should default-export one
`defineExtension({...})` or an array of extensions:

```ts
import { defineExtension } from "@earendil-works/pi-durable";

export default defineExtension({
  name: "my-extension",
  tools: [],
  sections: [],
  hooks: []
});
```

Extensions are loaded once when the harness starts. After adding or editing a module, ask the agent
to call `reload_harness` (or restart the container). The process closes storage cleanly and exits 0 so
Docker restarts it and the loader registers the new code.
