---
name: example-skill
description: Example domain skill demonstrating progressive disclosure; read this file before creating similar skills.
---

# Example Skill

This file shows the convention for workspace skills. Only the frontmatter `name` and `description` are injected into the system prompt on each turn; this body is read on demand when the skill is relevant.

## When to use

- You need a template for documenting a script you added to `/workspace/bin`.
- You want to confirm the frontmatter format discovery expects.

## Body

Keep skill instructions specific, short, and actionable:

1. State what the skill does.
2. Show the exact command or tool call.
3. List arguments and outputs.
4. Note failure modes or caveats.
