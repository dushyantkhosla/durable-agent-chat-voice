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

export type MemorySnapshot = Readonly<MemoryState>;

export type PromptSectionAdapter<Input, Context> = {
  readonly name: PromptSectionName;
  render(input: Input, context: Context): Promise<string | undefined>;
};

export type PromptAssembly<Input, Context> = {
  readonly sections: readonly PromptSectionAdapter<Input, Context>[];
};

export type PromptAssemblyOptions<Input extends object, Context> = {
  workspaceDir: string;
  readMemorySnapshot: (
    input: Input,
    context: Context
  ) => Promise<MemorySnapshot | undefined> | MemorySnapshot | undefined;
  discover?: (workspaceDir: string) => Promise<WorkspaceDiscovery>;
};

type PromptRenderOutcome = {
  readonly sections: ReadonlyMap<PromptSectionName, string | undefined>;
  readonly failures: ReadonlyMap<PromptSectionName, unknown>;
};

/**
 * Sections are adapters over one per-render outcome keyed by the input object:
 * separate adapters called for the same input share a single discovery scan
 * and budget; a new input starts a fresh render. Each adapter throws only its
 * own section failure, so callers keep per-section failure isolation.
 */
export function createPromptAssembly<Input extends object, Context>(
  options: PromptAssemblyOptions<Input, Context>
): PromptAssembly<Input, Context> {
  const discover = options.discover ?? discoverWorkspace;

  async function run(input: Input, context: Context): Promise<PromptRenderOutcome> {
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

    const sections = new Map<PromptSectionName, string | undefined>();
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
        sections.set(name, fitSection(name, await render()));
      } catch (error) {
        failures.set(name, error);
        sections.set(name, undefined);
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

  const renderCache = new WeakMap<object, Promise<PromptRenderOutcome>>();

  function renderFor(input: Input, context: Context): Promise<PromptRenderOutcome> {
    let pending = renderCache.get(input);
    if (!pending) {
      pending = run(input, context);
      renderCache.set(input, pending);
    }
    return pending;
  }

  const sections = PROMPT_SECTION_NAMES.map((name) => ({
    name,
    async render(input: Input, context: Context): Promise<string | undefined> {
      const result = await renderFor(input, context);
      if (result.failures.has(name)) throw result.failures.get(name);
      return result.sections.get(name);
    }
  }));

  return { sections };
}
