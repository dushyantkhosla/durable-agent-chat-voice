import type { ContentBlock, Message } from './types';

export function blocks(message: Message | undefined): ContentBlock[] {
  if (!message || !Array.isArray(message.content)) return [];
  return message.content.filter((block): block is ContentBlock => Boolean(block) && typeof block === 'object');
}

export function messageText(message: Message | undefined): string {
  if (!message) return '';
  if (typeof message.content === 'string') return message.content;
  return blocks(message)
    .filter((block) => block.type === 'text')
    .map((block) => block.text ?? '')
    .join('\n')
    .trim();
}

// Voice-originated turns are stored with a leading "[voice] " tag (see
// voice-gateway) so the agent knows to answer in spoken style; hide the
// implementation tag in the Chat transcript.
export const VOICE_TURN_PREFIX = '[voice] ';

export function userMessageText(message: Message | undefined): string {
  const text = messageText(message);
  return text.startsWith(VOICE_TURN_PREFIX) ? text.slice(VOICE_TURN_PREFIX.length) : text;
}
