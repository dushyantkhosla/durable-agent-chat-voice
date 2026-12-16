import { json } from '@sveltejs/kit';
import { getConversation } from '$lib/server/conversations';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const POST: RequestHandler = async ({ params }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });
  await conversation.abort(BACKGROUND_CONTEXT);
  return json({ ok: true });
};
