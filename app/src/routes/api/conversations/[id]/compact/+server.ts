import { json } from '@sveltejs/kit';
import { getConversation } from '$lib/server/conversations';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const POST: RequestHandler = async ({ params }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });
  try {
    const taskId = await conversation.compact(undefined, BACKGROUND_CONTEXT);
    return json({ taskId }, { status: 202 });
  } catch (error) {
    return json(
      { error: error instanceof Error ? error.message : String(error) },
      { status: 409 }
    );
  }
};
