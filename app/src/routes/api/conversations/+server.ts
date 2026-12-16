import { json } from '@sveltejs/kit';
import { createAgentConversation, listConversations } from '$lib/server/conversations';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const GET: RequestHandler = async () => {
  const runtime = await getRuntime();
  return json({ conversations: await listConversations(runtime) });
};

export const POST: RequestHandler = async () => {
  const runtime = await getRuntime();
  const conversation = await createAgentConversation(runtime);
  return json({ id: conversation.id }, { status: 201 });
};
