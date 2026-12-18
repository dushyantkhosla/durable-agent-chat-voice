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
  PROMPT_SECTION_NAMES,
  createPromptAssembly,
  type PromptSectionAdapter,
  type PromptSectionName,
  type PromptAssembly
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

function sectionAdapter(
  assembly: PromptAssembly<MemoryState, undefined>,
  name: PromptSectionName
): PromptSectionAdapter<MemoryState, undefined> {
  const adapter = assembly.sections.find((section) => section.name === name);
  assert.ok(adapter, `missing section adapter: ${name}`);
  return adapter;
}

function renderSection(
  assembly: PromptAssembly<MemoryState, undefined>,
  name: PromptSectionName,
  input: MemoryState
): Promise<string | undefined> {
  return sectionAdapter(assembly, name).render(input, undefined);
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
        readMemorySnapshot: (memory: MemoryState) => memory
      });

      assert.deepEqual(
        assembly.sections.map((section) => section.name),
        ['soul', 'available_tools_and_skills', 'current_state']
      );
      assert.equal(await renderSection(assembly, 'soul', snapshot), 'You are a helpful agent.');
      assert.equal(
        await renderSection(assembly, 'available_tools_and_skills', snapshot),
        `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`
      );
      assert.equal(
        await renderSection(assembly, 'current_state', snapshot),
        '- [pref] Prefers short answers'
      );
    });
  });

  it('shares one discovery scan across separate section adapters for the same input and rescans for a new input', async () => {
    await withWorkspace(async (dir) => {
      await writeFile(join(dir, 'soul.md'), 'soul v1');
      let scans = 0;
      let memoryReads = 0;
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (memory: MemoryState) => {
          memoryReads += 1;
          return memory;
        },
        discover: async (workspaceDir: string) => {
          scans += 1;
          return discoverWorkspace(workspaceDir);
        }
      });
      const firstInput: MemoryState = { items: [] };

      assert.equal(await renderSection(assembly, 'soul', firstInput), 'soul v1');
      assert.equal(scans, 1);
      assert.equal(memoryReads, 1);
      assert.equal(await renderSection(assembly, 'current_state', firstInput), undefined);
      assert.equal(await renderSection(assembly, 'available_tools_and_skills', firstInput), undefined);
      assert.equal(scans, 1);
      assert.equal(memoryReads, 1);

      await writeFile(join(dir, 'soul.md'), 'soul v2');
      await mkdir(join(dir, 'skills', 'fresh'));
      await writeFile(
        join(dir, 'skills', 'fresh', 'SKILL.md'),
        '---\nname: fresh\ndescription: New skill.\n---\n'
      );
      const secondInput: MemoryState = { items: [] };
      assert.equal(await renderSection(assembly, 'soul', secondInput), 'soul v2');
      assert.equal(scans, 2);
      assert.equal(memoryReads, 2);
      assert.match(
        (await renderSection(assembly, 'available_tools_and_skills', secondInput)) ?? '',
        /fresh: New skill\./
      );
      assert.equal(scans, 2);
    });
  });

  it('charges separate section adapters for the same input against one shared budget in order', async () => {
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
        readMemorySnapshot: (state: MemoryState) => state
      });

      let soul: string | undefined;
      let toolText: string | undefined;
      let stateText: string | undefined;
      const warnings = await captureWarnings(async () => {
        soul = await renderSection(assembly, 'soul', snapshot);
        toolText = await renderSection(assembly, 'available_tools_and_skills', snapshot);
        stateText = await renderSection(assembly, 'current_state', snapshot);
      });

      assert.equal(soul, soulText);
      assert.equal(toolText, available.slice(0, 10));
      const total = (soul?.length ?? 0) + (toolText?.length ?? 0);
      assert.equal(total, PROMPT_BUDGET_CHARS);
      assert.equal(stateText, undefined);
      assert.deepEqual(warnings, [
        `[agent] prompt budget exceeded: section "available_tools_and_skills" truncated by ${available.length - 10} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`,
        `[agent] prompt budget exceeded: section "current_state" truncated by ${memory.length} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`
      ]);
    });
  });

  it('gives each new input a fresh budget', async () => {
    await withWorkspace(async (dir) => {
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (state: MemoryState) => state
      });
      const huge: MemoryState = {
        items: [{ id: 'big', text: 'x'.repeat(PROMPT_BUDGET_CHARS), updatedAt: 1 }]
      };
      let first: string | undefined;
      await captureWarnings(async () => {
        first = await renderSection(assembly, 'current_state', huge);
      });
      assert.equal(
        first,
        `- [big] ${'x'.repeat(PROMPT_BUDGET_CHARS)}`.slice(0, PROMPT_BUDGET_CHARS)
      );

      const second = await renderSection(assembly, 'current_state', {
        items: [{ id: 'small', text: 'ok', updatedAt: 2 }]
      });
      assert.equal(second, '- [small] ok');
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
        readMemorySnapshot: (_state: MemoryState): MemoryState | undefined => {
          throw failure;
        }
      });
      const input: MemoryState = { items: [] };

      assert.equal(await renderSection(assembly, 'soul', input), 'soul text');
      assert.equal(
        await renderSection(assembly, 'available_tools_and_skills', input),
        `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`
      );
      await assert.rejects(
        renderSection(assembly, 'current_state', input),
        (error: unknown) => error === failure
      );
    });
  });

  it('isolates a discovery failure to the workspace sections while memory still renders', async () => {
    await withWorkspace(async (dir) => {
      const failure = new Error('workspace unreadable');
      const assembly = createPromptAssembly({
        workspaceDir: dir,
        readMemorySnapshot: (state: MemoryState) => state,
        discover: async () => {
          throw failure;
        }
      });
      const input: MemoryState = {
        items: [{ id: 'fact', text: 'still here', updatedAt: 1 }]
      };

      await assert.rejects(
        renderSection(assembly, 'soul', input),
        (error: unknown) => error === failure
      );
      await assert.rejects(
        renderSection(assembly, 'available_tools_and_skills', input),
        (error: unknown) => error === failure
      );
      assert.equal(
        await renderSection(assembly, 'current_state', input),
        '- [fact] still here'
      );
      assert.deepEqual(PROMPT_SECTION_NAMES, [
        'soul',
        'available_tools_and_skills',
        'current_state'
      ]);
    });
  });
});
