import { readdir, stat } from 'node:fs/promises';
import { join, relative, resolve, sep } from 'node:path';

export const WORKSPACE_DIR = process.env.WORKSPACE_DIR ?? '/workspace';
export const ARTIFACTS_DIR = join(WORKSPACE_DIR, 'artifacts');

export type ArtifactInfo = {
  path: string;
  name: string;
  size: number;
  modifiedAt: number;
};

export async function listArtifacts(): Promise<ArtifactInfo[]> {
  const items: ArtifactInfo[] = [];
  await walk(ARTIFACTS_DIR, items, 0);
  return items.sort((a, b) => b.modifiedAt - a.modifiedAt);
}

async function walk(dir: string, items: ArtifactInfo[], depth: number): Promise<void> {
  if (depth > 4) return;
  let entries;
  try {
    entries = await readdir(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (entry.name.startsWith('.')) continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      await walk(full, items, depth + 1);
      continue;
    }
    if (!entry.isFile()) continue;
    try {
      const info = await stat(full);
      items.push({
        path: relative(ARTIFACTS_DIR, full).split(sep).join('/'),
        name: entry.name,
        size: info.size,
        modifiedAt: Math.round(info.mtimeMs)
      });
    } catch {
      // File vanished between readdir and stat.
    }
  }
}

/** Resolve a client-supplied relative artifact path without allowing path traversal. */
export function resolveArtifactPath(relativePath: string): string | undefined {
  const base = resolve(ARTIFACTS_DIR);
  const target = resolve(base, relativePath);
  if (target !== base && !target.startsWith(base + sep)) return undefined;
  return target;
}
