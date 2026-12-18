import { json } from '@sveltejs/kit';
import { getConversation } from '$lib/server/conversations';
import { validateMessageContent } from '$lib/server/message-limit';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const POST: RequestHandler = async ({ params, request }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });

  const body = (await request.json().catch(() => ({}))) as {
    content?: unknown;
    whenBusy?: unknown;
    requestId?: unknown;
  };
  const validation = validateMessageContent(body.content);
  if (!validation.ok) return json({ error: validation.error }, { status: 400 });
  const content = validation.content;

  // whenBusy is native Pi Durable concurrency: "steer" joins the running
  // turn, "followUp" queues and starts the next run. No custom lock queue.
  const whenBusy = body.whenBusy === 'steer' ? 'steer' : 'followUp';
  const requestId = typeof body.requestId === 'string' && body.requestId ? body.requestId : undefined;

  try {
    const submission = await conversation.submit(
      { type: 'input', content, whenBusy, ...(requestId ? { requestId } : {}) },
      BACKGROUND_CONTEXT
    );
    return json({ id: submission.id }, { status: 202 });
  } catch (error) {
    return json(
      { error: error instanceof Error ? error.message : String(error) },
      { status: 409 }
    );
  }
};
