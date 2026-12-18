// No-dependency seam tests for prompt assembly.
// Run from the repo root: node --experimental-strip-types --test app/tests/prompt-assembly.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  PROMPT_BUDGET_CHARS,
  createPromptAssembly,
  type PromptRenderResult
} from '../src/lib/server/agent/prompt-assembly.ts';
import { discoverWorkspace } from '../src/lib/server/agent/discovery.ts';
import type { MemoryState } from '../src/lib/server/agent/memory-list.ts';

async function withWorkspace(run: (dir: string) => Promise<void>): Promise<void> {
  const dir = await mkdtemp(join(tmpdir(), 'prompt-assembly-test-'));
  try {
    await mkdir(join(dir, 'skills'), { recursive: true });
    await mkdir(join(dir, 'bin'), { recursive: true });
    await run(dir);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

function sectionText(result: PromptRenderResult, name: string): string | undefined {
  return result.sections.find((section) => section.name === name)?.text;
}

describe('prompt assembly seam', () => {
  it('renders the three model-visible sections in order from workspace and memory snapshot', async () => {
    await withWorkspace(async (dir) => {
      await writeFile(join(dir, 'soul.md'), 'You are a helpful agent.\n\n');
      await mkdir(join(dir, 'skills', 'greeter'));
      const skillPath = join(dir, 'skills', 'greeter', 'SKILL.md');
      await writeFile(skillPath, '---\nname: greet\ndescription: Greets people.\n---\n');
      const snapshot: MemoryState = { items: [{ id: 'pref', text: 'Prefers short answers', updatedAt: 1 }] };
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (memory: MemoryState | undefined) => memory
      });

      const result = await assembly.render(snapshot);

      assert.deepEqual(
        result.sections.map((section) => section.name),
        ['soul', 'available_tools_and_skills', 'current_state']
      );
      assert.equal(sectionText(result, 'soul'), 'You are a helpful agent.');
      assert.equal(
        sectionText(result, 'available_tools_and_skills'),
        `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`
      );
      assert.equal(sectionText(result, 'current_state'), '- [pref] Prefers short answers');
      assert.equal(result.failures.size, 0);
    });
  });
});
