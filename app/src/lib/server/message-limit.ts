/* Pure chat-message validation for the conversation messages route.
 * No external imports: safe to unit-test with plain Node, no SvelteKit needed. */

/** Generous cap matching the voice gateway's text-frame limit (12000 characters). */
export const MAX_MESSAGE_CHARS = 12_000;

export type MessageContentValidation =
  | { ok: true; content: string }
  | { ok: false; error: string };

/** Reject empty content and anything over the cap before it can be submitted. */
export function validateMessageContent(raw: unknown): MessageContentValidation {
  const content = typeof raw === 'string' ? raw : '';
  if (!content.trim()) return { ok: false, error: 'Message content is required' };
  if (content.length > MAX_MESSAGE_CHARS) {
    return { ok: false, error: `Message is too long (max ${MAX_MESSAGE_CHARS} characters).` };
  }
  return { ok: true, content };
}
