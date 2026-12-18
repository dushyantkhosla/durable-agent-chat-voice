// No-dependency test for workspace discovery rendering.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/discovery.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { discoverWorkspaceForRender } from '../src/lib/server/agent/discovery.ts';

async function withWorkspace(run: (dir: string) => Promise<void>): Promise<void> {
  const dir = await mkdtemp(join(tmpdir(), 'discovery-test-'));
  try {
    await mkdir(join(dir, 'skills'), { recursive: true });
    await mkdir(join(dir, 'bin'), { recursive: true });
    await run(dir);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

describe('discoverWorkspaceForRender', () => {
  it('shares one discovery pass across sections in a render and refreshes on the next render', async () => {
    await withWorkspace(async (dir) => {
      await writeFile(join(dir, 'soul.md'), 'soul v1');
      const firstRender = {};
      const first = await discoverWorkspaceForRender(firstRender, dir);
      assert.equal(first.soul, 'soul v1');

      await writeFile(join(dir, 'soul.md'), 'soul v2');
      await mkdir(join(dir, 'skills', 'fresh'));
      await writeFile(
        join(dir, 'skills', 'fresh', 'SKILL.md'),
        '---\nname: fresh\ndescription: New skill.\n---\n'
      );

      // Another section in the same render reuses the pass it already made.
      const sameRender = await discoverWorkspaceForRender(firstRender, dir);
      assert.equal(sameRender.soul, 'soul v1');
      assert.deepEqual(sameRender.skills, []);

      // A new render input discovers again, so edits and new skills appear next turn.
      const nextRender = {};
      const next = await discoverWorkspaceForRender(nextRender, dir);
      assert.equal(next.soul, 'soul v2');
      assert.deepEqual(next.skills.map((s) => s.name), ['fresh']);
      assert.equal(next.skills[0]!.description, 'New skill.');
    });
  });
});
