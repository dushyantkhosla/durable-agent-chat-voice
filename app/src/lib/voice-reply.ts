// Render-time parsing of a Written answer into its Spoken gist and detail.
// The stored text (and model-visible history) keeps the boundary marker; Chat
// and the voice screen hide it when displaying the message.

export const VOICE_DETAIL_MARKER = '[[voice-detail]]';

export type VoiceReplySections = {
  /** True when the reply contains a boundary marker outside fenced code. */
  hasMarker: boolean;
  /** The Spoken gist, or null when absent/empty. */
  gist: string | null;
  /** The detail text (or the whole reply when markerless), markers hidden. */
  detail: string;
};

function candidateStatus(line: string): 'prefix' | 'exact' | 'no' {
  let index = 0;
  while (index < line.length && (line[index] === ' ' || line[index] === '\t')) index += 1;
  const rest = line.slice(index);
  if (rest === '') return 'prefix';
  if (rest === VOICE_DETAIL_MARKER) return 'exact';
  if (rest.length < VOICE_DETAIL_MARKER.length && VOICE_DETAIL_MARKER.startsWith(rest)) {
    return 'prefix';
  }
  if (
    rest.startsWith(VOICE_DETAIL_MARKER) &&
    [...rest.slice(VOICE_DETAIL_MARKER.length)].every((ch) => ch === ' ' || ch === '\t' || ch === '\r')
  ) {
    return 'exact';
  }
  return 'no';
}

function stripBoundaryNewlines(text: string): string {
  return text.replace(/^[\r\n]+/, '').replace(/[\r\n]+$/, '');
}

export function splitVoiceReply(text: string): VoiceReplySections {
  if (!text) return { hasMarker: false, gist: null, detail: '' };

  const before: string[] = [];
  const after: string[] = [];
  let hasMarker = false;
  let boundarySeen = false;

  let pos = 0;
  while (pos < text.length) {
    const newline = text.indexOf('\n', pos);
    const lineEnd = newline === -1 ? text.length : newline + 1;
    const rawLine = text.slice(pos, lineEnd);
    pos = lineEnd;
    const content = rawLine.endsWith('\n') ? rawLine.slice(0, -1) : rawLine;
    const status = candidateStatus(content);
    if (status === 'exact') {
      hasMarker = true;
      if (!boundarySeen) boundarySeen = true;
      continue;
    }
    if (!boundarySeen) before.push(rawLine);
    else after.push(rawLine);
  }

  if (!hasMarker) {
    return { hasMarker: false, gist: null, detail: before.join('') };
  }
  const gistText = stripBoundaryNewlines(before.join(''));
  return {
    hasMarker: true,
    gist: gistText.trim() ? gistText : null,
    detail: stripBoundaryNewlines(after.join(''))
  };
}
