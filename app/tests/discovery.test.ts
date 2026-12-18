// No-dependency test for workspace discovery rendering.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/discovery.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  discoverWorkspace,
  discoverWorkspaceForRender,
  renderDiscovery
} from '../src/lib/server/agent/discovery.ts';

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

describe('discoverWorkspace and renderDiscovery', () => {
  it('renders name and description from well-formed frontmatter', async () => {
    await withWorkspace(async (dir) => {
      await mkdir(join(dir, 'skills', 'greeter'));
      await writeFile(
        join(dir, 'skills', 'greeter', 'SKILL.md'),
        '---\nname: greet\ndescription: Greets people.\n---\n\n# Greet\n\nBody text.\n'
      );
      const discovery = await discoverWorkspace(dir);
      const skillPath = join(dir, 'skills', 'greeter', 'SKILL.md');
      assert.deepEqual(discovery.skills, [{ name: 'greet', description: 'Greets people.', path: skillPath }]);
      assert.equal(
        renderDiscovery(discovery),
        `## Skills (read SKILL.md before using)\n- greet: Greets people. — ${skillPath}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`
      );
    });
  });

  it('keeps colons in descriptions and strips surrounding quotes', async () => {
    await withWorkspace(async (dir) => {
      await mkdir(join(dir, 'skills', 'colon'));
      await writeFile(
        join(dir, 'skills', 'colon', 'SKILL.md'),
        '---\nname: "colon-skill"\ndescription: "Use when: parsing values"\n---\n'
      );
      const discovery = await discoverWorkspace(dir);
      assert.equal(discovery.skills[0]!.name, 'colon-skill');
      assert.equal(discovery.skills[0]!.description, 'Use when: parsing values');
    });
  });

  it('falls back to directory name and first non-heading body line without frontmatter', async () => {
    await withWorkspace(async (dir) => {
      await mkdir(join(dir, 'skills', 'plain'));
      await writeFile(join(dir, 'skills', 'plain', 'SKILL.md'), '# Heading\n\nFirst real line.\nSecond line.\n');
      await mkdir(join(dir, 'skills', 'no-desc'));
      await writeFile(join(dir, 'skills', 'no-desc', 'SKILL.md'), '---\nname: named\n---\n\n# Body\nFallback line.\n');
      const discovery = await discoverWorkspace(dir);
      assert.deepEqual(discovery.skills, [
        {
          name: 'named',
          description: 'Fallback line.',
          path: join(dir, 'skills', 'no-desc', 'SKILL.md')
        },
        {
          name: 'plain',
          description: 'First real line.',
          path: join(dir, 'skills', 'plain', 'SKILL.md')
        }
      ]);
    });
  });

  it('reads only the head of a skill while parsing frontmatter and fallback line', async () => {
    await withWorkspace(async (dir) => {
      await mkdir(join(dir, 'skills', 'large'));
      await writeFile(
        join(dir, 'skills', 'large', 'SKILL.md'),
        '---\nname: large\ndescription: Huge body.\n---\n\n# Large\n\n' + 'x'.repeat(100_000)
      );
      await mkdir(join(dir, 'skills', 'large-fallback'));
      await writeFile(
        join(dir, 'skills', 'large-fallback', 'SKILL.md'),
        '# Heading\nFirst line.\n' + 'y'.repeat(100_000)
      );
      const discovery = await discoverWorkspace(dir);
      assert.deepEqual(
        discovery.skills.map(({ name, description }) => ({ name, description })),
        [
          { name: 'large', description: 'Huge body.' },
          { name: 'large-fallback', description: 'First line.' }
        ]
      );
    });
  });
});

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
