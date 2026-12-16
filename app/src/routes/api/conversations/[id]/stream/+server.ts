import { BACKGROUND_CONTEXT, withAbortSignal } from '@earendil-works/chord/context';
import { getConversation } from '$lib/server/conversations';
import type { ConversationView, WatchHandle } from '@earendil-works/pi-durable';
import type { RequestHandler } from './$types';
import { getRuntime } from '$lib/server/agent/harness';

export const GET: RequestHandler = async ({ params, request }) => {
  const runtime = await getRuntime();
  const conversation = await getConversation(runtime, params.id);
  if (!conversation) return new Response('Conversation not found', { status: 404 });

  const encoder = new TextEncoder();
  let closed = false;
  let watch: WatchHandle<ConversationView> | undefined;

  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      const send = (event: string, data: unknown) => {
        if (closed) return;
        try {
          controller.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`));
        } catch {
          closed = true;
        }
      };

      try {
        // Pi Durable watch: initial structural view + every committed change
        // (streamed partial answers, tool slots, inbox, compactions, entries).
        const context = withAbortSignal(request.signal, BACKGROUND_CONTEXT);
        const currentWatch = await conversation.watch(context, { min: 50, max: 100 });
        watch = currentWatch;
        send('snapshot', { value: currentWatch.value });
        currentWatch.start(async (call) => {
          if (call.kind === 'value') send('update', { value: call.value });
          else send('stream_error', { error: String(call.error) });
        });
        const end = await currentWatch.closed;
        send('end', { kind: end.kind });
        if (!closed) {
          closed = true;
          try {
            controller.close();
          } catch {
            // Client already disconnected.
          }
        }
      } catch (error) {
        send('stream_error', { error: error instanceof Error ? error.message : String(error) });
        if (!closed) {
          closed = true;
          try {
            controller.close();
          } catch {
            // Ignore.
          }
        }
      }
    },
    cancel() {
      closed = true;
      void watch?.stop();
    }
  });

  return new Response(stream, {
    headers: {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-cache, no-transform',
      connection: 'keep-alive',
      'x-accel-buffering': 'no'
    }
  });
};
