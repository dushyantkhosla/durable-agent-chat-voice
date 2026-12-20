import { json } from '@sveltejs/kit';
import { BACKGROUND_CONTEXT } from '@earendil-works/chord/context';
import { getConversation } from '$lib/server/conversations';
import { validateMessageContent } from '$lib/server/message-limit';
import { voiceContinuationEntryContent } from '$lib/voice/continuation-entry';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const POST: RequestHandler = async ({ params, request }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return json({ error: 'Conversation not found' }, { status: 404 });

  const body = (await request.json().catch(() => ({}))) as { text?: unknown };
  const validation = validateMessageContent(body.text);
  if (!validation.ok) return json({ error: validation.error }, { status: 400 });
  const text = validation.content;
  const timestamp = Date.now();

  try {
    // Display-only write: no `model`, `head`, or `edits`, so Pi Durable
    // appends it immediately even while a run streams and never generates.
    const submission = await conversation.submit(
      { type: 'write', entry: voiceContinuationEntryContent(text, timestamp) },
      BACKGROUND_CONTEXT
    );
    const settled = await submission.wait(BACKGROUND_CONTEXT);
    if (settled.status !== 'done' || settled.type !== 'write' || settled.entry === undefined) {
      return json({ error: 'Could not record the continuation.' }, { status: 409 });
    }
    return json(
      { id: String(settled.entry), entryId: settled.entry, text, timestamp },
      { status: 202 }
    );
  } catch (error) {
    return json(
      { error: error instanceof Error ? error.message : String(error) },
      { status: 409 }
    );
  }
};
