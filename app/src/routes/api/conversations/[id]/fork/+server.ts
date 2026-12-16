import { json } from '@sveltejs/kit';
import { getConversation, forkAgentConversation } from '$lib/server/conversations';
import type { EntryId } from '@earendil-works/pi-durable';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const POST: RequestHandler = async ({ params, request }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });

  const body = (await request.json().catch(() => ({}))) as { at?: unknown };
  const at = typeof body.at === 'number' && Number.isSafeInteger(body.at) ? (body.at as EntryId) : undefined;
  try {
    const forked = await forkAgentConversation(runtime, conversation.id, at);
    return json({ id: forked.id }, { status: 201 });
  } catch (error) {
    return json(
      { error: error instanceof Error ? error.message : String(error) },
      { status: 400 }
    );
  }
};
