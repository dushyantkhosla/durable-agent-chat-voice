/* Pure per-render prompt budget shared across harness sections.
 * No external imports: safe to unit-test with plain Node, no Harness needed. */

/**
 * Total characters the always-on prompt sections (soul, skills/scripts, hot
 * memory) may contribute per model render, in render order. ~10k tokens at
 * 4 chars/token; fits the shipped soul (~7 KB) plus a full 50-item memory at
 * the 500-char item cap (~26 KB), so only genuinely oversized content truncates.
 */
export const PROMPT_BUDGET_CHARS = 40_000;

type RenderBudget = { remaining: number };

/** Per-render key object shared by prompt sections (see discoverWorkspaceForRender). */
export type PromptRenderKey = object;

// Sections receive the same `input` object per render (see
// discoverWorkspaceForRender); a new render gets a fresh budget.
const renderBudgets = new WeakMap<PromptRenderKey, RenderBudget>();

function budgetFor(renderKey: PromptRenderKey): RenderBudget {
  let budget = renderBudgets.get(renderKey);
  if (!budget) {
    budget = { remaining: PROMPT_BUDGET_CHARS };
    renderBudgets.set(renderKey, budget);
  }
  return budget;
}

/**
 * Fit one rendered section into the render's remaining budget.
 * Fits unchanged and charges its characters; otherwise truncates to what is
 * left, logs a warning naming the section, and returns undefined when nothing
 * fits. Section text never exceeds PROMPT_BUDGET_CHARS in total.
 */
export function applyPromptBudget(
  renderKey: PromptRenderKey,
  section: string,
  text: string | undefined
): string | undefined {
  if (text === undefined || text.length === 0) return text;
  const budget = budgetFor(renderKey);
  if (text.length <= budget.remaining) {
    budget.remaining -= text.length;
    return text;
  }
  const kept = text.slice(0, budget.remaining);
  const dropped = text.length - kept.length;
  budget.remaining = 0;
  console.warn(
    `[agent] prompt budget exceeded: section "${section}" truncated by ${dropped} characters (budget ${PROMPT_BUDGET_CHARS} characters per render).`
  );
  return kept || undefined;
}
