import { json } from '@sveltejs/kit';
import { getConversation } from '$lib/server/conversations';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const GET: RequestHandler = async ({ params }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });
  return json({ id: conversation.id });
};
