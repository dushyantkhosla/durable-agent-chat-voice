import { discoverWorkspace, renderDiscovery, type WorkspaceDiscovery } from './discovery.ts';
import { renderMemory, type MemoryState } from './memory-list.ts';

/**
 * Total characters the always-on prompt sections (soul, skills/scripts, hot
 * memory) may contribute per model render, in render order. ~10k tokens at
 * 4 chars/token; fits the shipped soul (~7 KB) plus a full 50-item memory at
 * the 500-char item cap (~26 KB), so only genuinely oversized content truncates.
 */
export const PROMPT_BUDGET_CHARS = 40_000;

export const PROMPT_SECTION_NAMES = ['soul', 'available_tools_and_skills', 'current_state'] as const;
export type PromptSectionName = (typeof PROMPT_SECTION_NAMES)[number];

export type PromptSectionOutput = {
  readonly name: PromptSectionName;
  readonly text: string | undefined;
};

export type PromptRenderResult = {
  readonly sections: readonly PromptSectionOutput[];
  readonly failures: ReadonlyMap<PromptSectionName, unknown>;
};

export type MemorySnapshot = Readonly<MemoryState>;

export type PromptAssemblyOptions<Input, Context> = {
  workspaceDir: string;
  readMemorySnapshot: (
    input: Input,
    context: Context
  ) => Promise<MemorySnapshot | undefined> | MemorySnapshot | undefined;
  discover?: (workspaceDir: string) => Promise<WorkspaceDiscovery>;
};

export type PromptSectionAdapter<Input, Context> = {
  readonly name: PromptSectionName;
  render(input: Input, context: Context): Promise<string | undefined>;
};

export type PromptAssembly<Input, Context> = {
  render(input: Input, context?: Context): Promise<PromptRenderResult>;
  readonly sections: readonly PromptSectionAdapter<Input, Context>[];
};

export function createPromptAssembly<Input = undefined, Context = undefined>(
  options: PromptAssemblyOptions<Input, Context>
): PromptAssembly<Input, Context> {
  const discover = options.discover ?? discoverWorkspace;

  async function run(input: Input, context: Context): Promise<PromptRenderResult> {
    let remaining = PROMPT_BUDGET_CHARS;
    function fitSection(section: PromptSectionName, text: string | undefined): string | undefined {
      if (text === undefined || text.length === 0) return text;
      if (text.length <= remaining) {
        remaining -= text.length;
        return text;
      }
      const kept = text.slice(0, remaining);
      const dropped = text.length - kept.length;
      remaining = 0;
      console.warn(
        `[agent] prompt budget exceeded: section "${section}" truncated by ${dropped} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`
      );
      return kept || undefined;
    }

    const sections: PromptSectionOutput[] = [];
    const failures = new Map<PromptSectionName, unknown>();

    let discovery: WorkspaceDiscovery | undefined;
    let discoveryError: unknown;
    let discoveryFailed = false;
    try {
      discovery = await discover(options.workspaceDir);
    } catch (error) {
      discoveryFailed = true;
      discoveryError = error;
    }

    async function renderSection(
      name: PromptSectionName,
      render: () => Promise<string | undefined> | string | undefined
    ): Promise<void> {
      try {
        sections.push({ name, text: fitSection(name, await render()) });
      } catch (error) {
        failures.set(name, error);
        sections.push({ name, text: undefined });
      }
    }

    await renderSection('soul', () => {
      if (discoveryFailed) throw discoveryError;
      return discovery!.soul.trim() || undefined;
    });
    await renderSection('available_tools_and_skills', () => {
      if (discoveryFailed) throw discoveryError;
      return renderDiscovery(discovery!);
    });
    await renderSection('current_state', async () =>
      renderMemory(await options.readMemorySnapshot(input, context))
    );

    return { sections, failures };
  }

  const renderCache = new WeakMap<object, Promise<PromptRenderResult>>();

  function renderFor(input: Input, context: Context): Promise<PromptRenderResult> {
    const key = input as object;
    let pending = renderCache.get(key);
    if (!pending) {
      pending = run(input, context);
      renderCache.set(key, pending);
    }
    return pending;
  }

  const sections = PROMPT_SECTION_NAMES.map((name) => ({
    name,
    async render(input: Input, context: Context): Promise<string | undefined> {
      const result = await renderFor(input, context);
      if (result.failures.has(name)) throw result.failures.get(name);
      return result.sections.find((section) => section.name === name)?.text;
    }
  }));

  return {
    render(input: Input, context?: Context): Promise<PromptRenderResult> {
      return run(input, context as Context);
    },
    sections
  };
}
