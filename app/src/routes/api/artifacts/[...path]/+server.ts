import { readFile, stat } from 'node:fs/promises';
import { basename } from 'node:path';
import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import {
  artifactResponseHeaders,
  resolveRealArtifactPath
} from '../../../../lib/server/artifacts.ts';

export const GET: RequestHandler = async ({ params, url }) => {
  let target: string | undefined;
  try {
    target = await resolveRealArtifactPath(params.path);
  } catch {
    return json({ error: 'Artifact not found' }, { status: 404 });
  }
  if (!target) return json({ error: 'Invalid path' }, { status: 400 });
  try {
    const info = await stat(target);
    if (!info.isFile()) return json({ error: 'Not a file' }, { status: 404 });
    const data = await readFile(target);
    const headers = artifactResponseHeaders({
      filename: basename(target),
      size: info.size,
      inline: url.searchParams.get('inline') === '1'
    });
    return new Response(data, { headers });
  } catch {
    return json({ error: 'Artifact not found' }, { status: 404 });
  }
};
