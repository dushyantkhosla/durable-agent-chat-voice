// No-dependency test for the per-render prompt budget helpers.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/prompt-budget.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  PROMPT_BUDGET_CHARS,
  applyPromptBudget
} from '../src/lib/server/agent/prompt-budget.ts';

function captureWarnings(run: () => void): string[] {
  const warnings: string[] = [];
  const original = console.warn;
  console.warn = (...args: unknown[]) => {
    warnings.push(args.map(String).join(' '));
  };
  try {
    run();
  } finally {
    console.warn = original;
  }
  return warnings;
}

describe('applyPromptBudget', () => {
  it('leaves sections under the total budget untouched without warnings', () => {
    const render = {};
    const soul = 's'.repeat(1000);
    const skills = 'k'.repeat(1000);
    const memory = 'm'.repeat(1000);
    const warnings = captureWarnings(() => {
      assert.equal(applyPromptBudget(render, 'soul', soul), soul);
      assert.equal(applyPromptBudget(render, 'available_tools_and_skills', skills), skills);
      assert.equal(applyPromptBudget(render, 'current_state', memory), memory);
    });
    assert.deepEqual(warnings, []);
  });

  it('truncates the section that crosses the total budget and warns naming it', () => {
    const render = {};
    const soul = 'a'.repeat(PROMPT_BUDGET_CHARS - 10);
    let skillsResult: string | undefined;
    let memoryResult: string | undefined;
    const warnings = captureWarnings(() => {
      assert.equal(applyPromptBudget(render, 'soul', soul), soul);
      skillsResult = applyPromptBudget(render, 'available_tools_and_skills', 'b'.repeat(50));
      memoryResult = applyPromptBudget(render, 'current_state', '- [id] fact\n');
    });
    assert.equal(skillsResult, 'b'.repeat(10));
    assert.equal(memoryResult, undefined);
    assert.equal(warnings.length, 2);
    assert.match(warnings[0]!, /available_tools_and_skills/);
    assert.match(warnings[1]!, /current_state/);
    assert.ok(soul.length + (skillsResult?.length ?? 0) <= PROMPT_BUDGET_CHARS);
  });

  it('tracks each render independently by its input key', () => {
    const firstRender = {};
    const secondRender = {};
    const full = 'x'.repeat(PROMPT_BUDGET_CHARS);
    const warnings = captureWarnings(() => {
      assert.equal(applyPromptBudget(firstRender, 'soul', full), full);
      assert.equal(applyPromptBudget(firstRender, 'current_state', 'more'), undefined);
      assert.equal(applyPromptBudget(secondRender, 'soul', full), full);
    });
    assert.equal(warnings.length, 1);
    assert.match(warnings[0]!, /current_state/);
  });

  it('passes undefined sections through without consuming budget', () => {
    const render = {};
    assert.equal(applyPromptBudget(render, 'soul', undefined), undefined);
    const full = 'x'.repeat(PROMPT_BUDGET_CHARS);
    assert.equal(applyPromptBudget(render, 'available_tools_and_skills', full), full);
  });
});
