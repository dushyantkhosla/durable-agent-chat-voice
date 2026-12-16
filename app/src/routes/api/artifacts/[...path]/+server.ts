import { readFile, stat } from 'node:fs/promises';
import { basename, extname } from 'node:path';
import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import { resolveArtifactPath } from '$lib/server/artifacts';

const MIME: Record<string, string> = {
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
  '.html': 'text/html; charset=utf-8',
  '.zip': 'application/zip'
};

export const GET: RequestHandler = async ({ params, url }) => {
  const target = resolveArtifactPath(params.path);
  if (!target) return json({ error: 'Invalid path' }, { status: 400 });
  try {
    const info = await stat(target);
    if (!info.isFile()) return json({ error: 'Not a file' }, { status: 404 });
    const data = await readFile(target);
    const filename = basename(target);
    const mime = MIME[extname(filename).toLowerCase()] ?? 'application/octet-stream';
    const disposition = url.searchParams.get('inline') === '1' ? 'inline' : 'attachment';
    return new Response(data, {
      headers: {
        'content-type': mime,
        'content-length': String(info.size),
        'content-disposition': `${disposition}; filename="${filename.replace(/"/g, '')}"`
      }
    });
  } catch {
    return json({ error: 'Artifact not found' }, { status: 404 });
  }
};
