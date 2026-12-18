import { constants } from 'node:fs';
import { access, open, readFile, readdir, type FileHandle } from 'node:fs/promises';
import { join } from 'node:path';
import type { PromptRenderKey } from './prompt-budget';

export type DiscoveredSkill = { name: string; description: string; path: string };
export type WorkspaceDiscovery = { soul: string; skills: DiscoveredSkill[]; scripts: string[] };

/** Only frontmatter and the fallback first line are parsed; body stays progressive disclosure. */
const SKILL_HEAD_BYTES = 16 * 1024;

const renderDiscoveries = new WeakMap<PromptRenderKey, Promise<WorkspaceDiscovery>>();

/**
 * Share one discovery pass across all prompt sections rendered for a single
 * model request. Sections receive the same `input` object per render; a new
 * render has a new object, so later edits and new skills are seen next turn.
 */
export function discoverWorkspaceForRender(
  input: PromptRenderKey,
  workspaceDir: string
): Promise<WorkspaceDiscovery> {
  let discovery = renderDiscoveries.get(input);
  if (!discovery) {
    discovery = discoverWorkspace(workspaceDir);
    renderDiscoveries.set(input, discovery);
  }
  return discovery;
}

/**
 * Scanned before every model turn. Pi Durable does not auto-discover soul.md,
 * SKILL.md files, or scripts, so files created in one turn are visible in the next.
 */
export async function discoverWorkspace(workspaceDir: string): Promise<WorkspaceDiscovery> {
  const [soul, skills, scripts] = await Promise.all([
    readFile(join(workspaceDir, 'soul.md'), 'utf8').catch(() => ''),
    discoverSkills(join(workspaceDir, 'skills')),
    discoverScripts(join(workspaceDir, 'bin'))
  ]);
  return { soul, skills, scripts };
}

async function discoverSkills(skillsDir: string): Promise<DiscoveredSkill[]> {
  const entries = await readdir(skillsDir, { withFileTypes: true }).catch(() => []);
  const skills: DiscoveredSkill[] = [];
  for (const entry of entries) {
    if (!entry.isDirectory() || entry.name.startsWith('.')) continue;
    const path = join(skillsDir, entry.name, 'SKILL.md');
    const head = await readSkillHead(path);
    if (head === undefined) continue;
    const { name, description } = parseFrontmatter(head, entry.name);
    skills.push({ name, description, path });
  }
  return skills.sort((a, b) => a.name.localeCompare(b.name));
}

async function readSkillHead(path: string): Promise<string | undefined> {
  let handle: FileHandle | undefined;
  try {
    handle = await open(path, 'r');
    const buffer = Buffer.allocUnsafe(SKILL_HEAD_BYTES);
    const { bytesRead } = await handle.read(buffer, 0, SKILL_HEAD_BYTES, 0);
    return buffer.subarray(0, bytesRead).toString('utf8');
  } catch {
    return undefined;
  } finally {
    await handle?.close().catch(() => {});
  }
}

/** Parse only YAML frontmatter name/description; the body stays progressive disclosure. */
function parseFrontmatter(markdown: string, fallbackName: string): { name: string; description: string } {
  const match = markdown.match(/^---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)/);
  let name = fallbackName;
  let description = '';
  if (match) {
    for (const line of match[1].split(/\r?\n/)) {
      const field = line.match(/^([A-Za-z0-9_-]+)\s*:\s*(.*)$/);
      if (!field) continue;
      const value = field[2].trim().replace(/^["']|["']$/g, '');
      if (field[1] === 'name' && value) name = value;
      if (field[1] === 'description') description = value;
    }
  }
  if (!description) {
    const body = match ? markdown.slice(match[0].length) : markdown;
    description = body.split(/\r?\n/).map((line) => line.trim()).find((line) => line && !line.startsWith('#')) ?? '';
  }
  return { name, description };
}

async function discoverScripts(binDir: string): Promise<string[]> {
  const entries = await readdir(binDir, { withFileTypes: true }).catch(() => []);
  const scripts: string[] = [];
  for (const entry of entries) {
    if (entry.name.startsWith('.') || (!entry.isFile() && !entry.isSymbolicLink())) continue;
    const path = join(binDir, entry.name);
    try {
      await access(path, constants.X_OK);
      scripts.push(path);
    } catch {
      // Not executable.
    }
  }
  return scripts.sort();
}

export function renderDiscovery({ skills, scripts }: WorkspaceDiscovery): string | undefined {
  const sections: string[] = [];
  if (skills.length) {
    sections.push(
      '## Skills (read SKILL.md before using)\n' +
        skills.map((s) => `- ${s.name}: ${s.description || 'No description'} — ${s.path}`).join('\n')
    );
  }
  if (scripts.length) {
    sections.push('## Executable scripts on PATH\n' + scripts.map((s) => `- ${s}`).join('\n'));
  }
  if (!sections.length) return undefined;
  return `${sections.join('\n\n')}\n\nIf no skill fits, write a script under /workspace/bin and document it in /workspace/skills/<name>/SKILL.md.`;
}
