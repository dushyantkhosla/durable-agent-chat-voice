import { json } from '@sveltejs/kit';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';
import { MemoryDoc } from '$lib/server/agent/memory';

export const GET: RequestHandler = async () => {
  const runtime = await getRuntime();
  const state = await runtime.harness.snapshot(MemoryDoc, BACKGROUND_CONTEXT);
  return json({ items: state?.items ?? [] });
};
