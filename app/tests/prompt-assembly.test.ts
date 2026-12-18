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

async function captureWarnings(run: () => Promise<void>): Promise<string[]> {
  const warnings: string[] = [];
  const original = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  try {
    await run();
  } finally {
    console.warn = original;
  }
  return warnings;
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

  it('discovers the workspace once per render and rescans on the next render', async () => {
    await withWorkspace(async (dir) => {
      await writeFile(join(dir, 'soul.md'), 'soul v1');
      let scans = 0;
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (memory: MemoryState | undefined) => memory,
        discover: async (workspaceDir: string) => {
          scans += 1;
          return discoverWorkspace(workspaceDir);
        }
      });

      const first = await assembly.render({ items: [] });
      assert.equal(scans, 1);
      assert.equal(sectionText(first, 'soul'), 'soul v1');

      await writeFile(join(dir, 'soul.md'), 'soul v2');
      await mkdir(join(dir, 'skills', 'fresh'));
      await writeFile(
        join(dir, 'skills', 'fresh', 'SKILL.md'),
        '---\nname: fresh\ndescription: New skill.\n---\n'
      );
      const second = await assembly.render({ items: [] });
      assert.equal(scans, 2);
      assert.equal(sectionText(second, 'soul'), 'soul v2');
      assert.match(sectionText(second, 'available_tools_and_skills') ?? '', /fresh: New skill\./);
    });
  });

  it('charges sections against one shared budget in order and truncates later sections', async () => {
    await withWorkspace(async (dir) => {
      const soulText = 'a'.repeat(PROMPT_BUDGET_CHARS - 10);
      await writeFile(join(dir, 'soul.md'), soulText);
      await mkdir(join(dir, 'skills', 'greeter'));
      const skillPath = join(dir, 'skills', 'greeter', 'SKILL.md');
      await writeFile(skillPath, '---\nname: greet\ndescription: Greets people.\n---\n');
      const available = `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`;
      const memory = '- [fact] Needs remembering';
      const snapshot: MemoryState = { items: [{ id: 'fact', text: 'Needs remembering', updatedAt: 1 }] };
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (state: MemoryState | undefined) => state
      });

      let result: PromptRenderResult | undefined;
      const warnings = await captureWarnings(async () => {
        result = await assembly.render(snapshot);
      });

      assert.ok(result);
      assert.equal(sectionText(result, 'soul'), soulText);
      assert.equal(sectionText(result, 'available_tools_and_skills'), available.slice(0, 10));
      assert.equal(sectionText(result, 'current_state'), undefined);
      const total = result.sections.reduce((sum, section) => sum + (section.text?.length ?? 0), 0);
      assert.equal(total, PROMPT_BUDGET_CHARS);
      assert.deepEqual(warnings, [
        `[agent] prompt budget exceeded: section "available_tools_and_skills" truncated by ${available.length - 10} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`,
        `[agent] prompt budget exceeded: section "current_state" truncated by ${memory.length} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`
      ]);
    });
  });

  it('gives each new render a fresh budget', async () => {
    await withWorkspace(async (dir) => {
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (state: MemoryState | undefined) => state
      });
      const huge: MemoryState = {
        items: [{ id: 'big', text: 'x'.repeat(PROMPT_BUDGET_CHARS), updatedAt: 1 }]
      };
      let first: PromptRenderResult | undefined;
      await captureWarnings(async () => {
        first = await assembly.render(huge);
      });
      assert.ok(first);
      assert.equal(
        sectionText(first, 'current_state'),
        `- [big] ${'x'.repeat(PROMPT_BUDGET_CHARS)}`.slice(0, PROMPT_BUDGET_CHARS)
      );

      const second = await assembly.render({ items: [{ id: 'small', text: 'ok', updatedAt: 2 }] });
      assert.equal(sectionText(second, 'current_state'), '- [small] ok');
    });
  });

  it('isolates a failing memory section while workspace sections still render', async () => {
    await withWorkspace(async (dir) => {
      await writeFile(join(dir, 'soul.md'), 'soul text');
      await mkdir(join(dir, 'skills', 'greeter'));
      const skillPath = join(dir, 'skills', 'greeter', 'SKILL.md');
      await writeFile(skillPath, '---\nname: greet\ndescription: Greets people.\n---\n');
      const failure = new Error('memory unavailable');
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (_state: MemoryState | undefined): MemoryState | undefined => {
          throw failure;
        }
      });

      const result = await assembly.render({ items: [] });

      assert.equal(sectionText(result, 'soul'), 'soul text');
      assert.equal(
        sectionText(result, 'available_tools_and_skills'),
        `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`
      );
      assert.equal(sectionText(result, 'current_state'), undefined);
      assert.equal(result.failures.size, 1);
      assert.equal(result.failures.get('current_state'), failure);
    });
  });

  it('isolates a discovery failure to the workspace sections while memory still renders', async () => {
    await withWorkspace(async (dir) => {
      const failure = new Error('workspace unreadable');
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (state: MemoryState | undefined) => state,
        discover: async () => {
          throw failure;
        }
      });

      const result = await assembly.render({ items: [{ id: 'fact', text: 'still here', updatedAt: 1 }] });

      assert.equal(sectionText(result, 'soul'), undefined);
      assert.equal(sectionText(result, 'available_tools_and_skills'), undefined);
      assert.equal(sectionText(result, 'current_state'), '- [fact] still here');
      assert.equal(result.failures.size, 2);
      assert.equal(result.failures.get('soul'), failure);
      assert.equal(result.failures.get('available_tools_and_skills'), failure);
    });
  });
});
