import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import { listArtifacts } from '$lib/server/artifacts';

export const GET: RequestHandler = async () => {
  return json({ artifacts: await listArtifacts() });
};
