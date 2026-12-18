import { readdir, realpath, stat } from 'node:fs/promises';
import { extname, join, relative, resolve, sep } from 'node:path';

export const WORKSPACE_DIR = process.env.WORKSPACE_DIR ?? '/workspace';
export const ARTIFACTS_DIR = join(WORKSPACE_DIR, 'artifacts');
export const MAX_ARTIFACT_BYTES = 100 * 1024 * 1024;

export function exceedsArtifactSizeCap(size: number): boolean {
  return size > MAX_ARTIFACT_BYTES;
}

const ARTIFACT_MIME: Record<string, string> = {
  '.pdf': 'application/pdf',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.svg': 'image/svg+xml',
  '.json': 'application/json',
  '.txt': 'text/plain; charset=utf-8',
  '.md': 'text/markdown; charset=utf-8',
  '.csv': 'text/csv; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.zip': 'application/zip'
};

const SCRIPTABLE_EXTENSIONS = new Set(['.htm', '.html', '.svg']);

export function artifactMimeType(filename: string): string {
  return ARTIFACT_MIME[extname(filename).toLowerCase()] ?? 'application/octet-stream';
}

export function artifactDisposition(filename: string, inline: boolean): 'inline' | 'attachment' {
  const extension = extname(filename).toLowerCase();
  if (inline && !SCRIPTABLE_EXTENSIONS.has(extension)) return 'inline';
  return 'attachment';
}

export function artifactResponseHeaders(options: {
  filename: string;
  size: number;
  inline: boolean;
}): Record<string, string> {
  const { filename, size, inline } = options;
  const disposition = artifactDisposition(filename, inline);
  const safeFilename = filename.replace(/"/g, '');
  return {
    'content-type': artifactMimeType(filename),
    'content-length': String(size),
    'content-disposition': `${disposition}; filename="${safeFilename}"`,
    'content-security-policy': "default-src 'none'; sandbox",
    'x-content-type-options': 'nosniff'
  };
}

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
export function resolveArtifactPath(
  relativePath: string,
  artifactsDir = ARTIFACTS_DIR
): string | undefined {
  const base = resolve(artifactsDir);
  const target = resolve(base, relativePath);
  if (target !== base && !target.startsWith(base + sep)) return undefined;
  return target;
}

/**
 * Resolve an artifact path after following symlinks, rejecting anything whose
 * real path escapes the real artifacts directory. Filesystem errors (such as a
 * missing artifact) propagate so callers can report not-found.
 */
export async function resolveRealArtifactPath(
  relativePath: string,
  artifactsDir = ARTIFACTS_DIR
): Promise<string | undefined> {
  const lexicalTarget = resolveArtifactPath(relativePath, artifactsDir);
  if (!lexicalTarget) return undefined;
  const [realBase, realTarget] = await Promise.all([
    realpath(resolve(artifactsDir)),
    realpath(lexicalTarget)
  ]);
  if (realTarget !== realBase && !realTarget.startsWith(realBase + sep)) return undefined;
  return realTarget;
}
