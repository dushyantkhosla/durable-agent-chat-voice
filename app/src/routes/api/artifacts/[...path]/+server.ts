import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { basename } from 'node:path';
import { Readable } from 'node:stream';
import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import {
  artifactResponseHeaders,
  exceedsArtifactSizeCap,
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
    if (exceedsArtifactSizeCap(info.size)) {
      return json({ error: 'Artifact too large' }, { status: 413 });
    }
    const headers = artifactResponseHeaders({
      filename: basename(target),
      size: info.size,
      inline: url.searchParams.get('inline') === '1'
    });
    const body = Readable.toWeb(createReadStream(target)) as unknown as BodyInit;
    return new Response(body, { headers });
  } catch {
    return json({ error: 'Artifact not found' }, { status: 404 });
  }
};
