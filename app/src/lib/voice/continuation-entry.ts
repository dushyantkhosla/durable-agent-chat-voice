/**
 * Display-only transcript entries for spoken playback continuations.
 *
 * A continuation ("go on") is recorded as a passive Pi Durable write entry:
 * it appears in the transcript as a user voice turn but contributes nothing
 * to model context and never starts an assistant run.
 */

export const VOICE_CONTINUATION_KIND = 'app.voice-continuation';

export type VoiceContinuationEntryData = {
  text: string;
  timestamp: number;
};

export function voiceContinuationEntryContent(
  text: string,
  timestamp: number = Date.now()
): { kind: typeof VOICE_CONTINUATION_KIND; data: VoiceContinuationEntryData } {
  return { kind: VOICE_CONTINUATION_KIND, data: { text, timestamp } };
}

export function voiceContinuationEntryText(entry: {
  kind?: unknown;
  data?: unknown;
}): string | undefined {
  if (entry.kind !== VOICE_CONTINUATION_KIND) return undefined;
  const data = entry.data;
  if (!data || typeof data !== 'object') return undefined;
  const text = (data as { text?: unknown }).text;
  if (typeof text !== 'string' || !text.trim()) return undefined;
  return text;
}
