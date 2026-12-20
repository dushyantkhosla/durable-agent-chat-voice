// Render-time parsing of a Written answer into its Spoken gist and detail.
// The stored text (and model-visible history) keeps the boundary marker; Chat
// and the voice screen hide it when displaying the message.

export const VOICE_DETAIL_MARKER = '[[voice-detail]]';
export const VOICE_TAG_LINE = '[[voice]]';

export type VoiceReplySections = {
  /** True when the reply contains a boundary marker outside fenced code. */
  hasMarker: boolean;
  /** The Spoken gist, or null when absent/empty. */
  gist: string | null;
  /** The detail text (or the whole reply when markerless), markers hidden. */
  detail: string;
};

export function markerStatus(line: string): 'prefix' | 'exact' | 'hidden' | 'no' {
  let index = 0;
  while (index < line.length && (line[index] === ' ' || line[index] === '\t')) index += 1;
  const rest = line.slice(index);
  if (rest === '') return 'prefix';
  if (rest === VOICE_DETAIL_MARKER) return 'exact';
  if (rest === VOICE_TAG_LINE) return 'hidden';
  if (rest.length < VOICE_DETAIL_MARKER.length && VOICE_DETAIL_MARKER.startsWith(rest)) {
    return 'prefix';
  }
  if (rest.length < VOICE_TAG_LINE.length && VOICE_TAG_LINE.startsWith(rest)) {
    return 'prefix';
  }
  if (
    rest.startsWith(VOICE_DETAIL_MARKER) &&
    [...rest.slice(VOICE_DETAIL_MARKER.length)].every((ch) => ch === ' ' || ch === '\t' || ch === '\r')
  ) {
    return 'exact';
  }
  if (
    rest.startsWith(VOICE_TAG_LINE) &&
    [...rest.slice(VOICE_TAG_LINE.length)].every((ch) => ch === ' ' || ch === '\t' || ch === '\r')
  ) {
    return 'hidden';
  }
  return 'no';
}

function stripBoundaryNewlines(text: string): string {
  return text.replace(/^[\r\n]+/, '').replace(/[\r\n]+$/, '');
}

type FenceMark = { char: string; length: number };
type FenceStage = 'leading' | 'chars' | 'info' | 'prose' | 'invalid' | 'trailing';

// Mirrors voice-gateway's SpokenReplyStream fence tracker so Chat and speech
// agree on which marker lines are code content.
class FenceTracker {
  inFence: FenceMark | null = null;
  private stage: FenceStage = 'leading';
  private char: string | null = null;
  private count = 0;
  private indent = 0;
  private open: FenceMark | null = null;

  resetLine(): void {
    this.stage = 'leading';
    this.char = null;
    this.count = 0;
    this.indent = 0;
    this.open = null;
  }

  track(ch: string): void {
    if (this.inFence === null) {
      if (this.stage === 'leading') {
        if ((ch === ' ' || ch === '\t') && this.indent < 3) this.indent += 1;
        else if (ch === '`' || ch === '~') {
          this.stage = 'chars';
          this.char = ch;
          this.count = 1;
        } else this.stage = 'prose';
      } else if (this.stage === 'chars') {
        if (ch === this.char) this.count += 1;
        else if (this.count >= 3 && this.char !== null) {
          this.open = { char: this.char, length: this.count };
          this.stage = 'info';
        } else this.stage = 'prose';
      }
      return;
    }

    const fence = this.inFence;
    if (this.stage === 'leading') {
      if ((ch === ' ' || ch === '\t') && this.indent < 3) this.indent += 1;
      else if (ch === fence.char) {
        this.stage = 'chars';
        this.char = fence.char;
        this.count = 1;
      } else this.stage = 'invalid';
    } else if (this.stage === 'chars') {
      if (ch === fence.char) this.count += 1;
      else if (ch === ' ' || ch === '\t') {
        if (this.count >= fence.length) this.stage = 'trailing';
        else this.stage = 'invalid';
      } else this.stage = 'invalid';
    } else if (this.stage === 'trailing') {
      if (ch !== ' ' && ch !== '\t') this.stage = 'invalid';
    }
  }

  newline(): void {
    if (this.inFence === null) {
      if (this.stage === 'chars' && this.char !== null && this.count >= 3) {
        this.inFence = { char: this.char, length: this.count };
      } else if (this.open !== null) {
        this.inFence = this.open;
      }
    } else if (
      (this.stage === 'chars' || this.stage === 'trailing') &&
      this.count >= this.inFence.length
    ) {
      this.inFence = null;
    }
    this.resetLine();
  }
}

export function splitVoiceReply(text: string): VoiceReplySections {
  if (!text) return { hasMarker: false, gist: null, detail: '' };

  const before: string[] = [];
  const after: string[] = [];
  const fence = new FenceTracker();
  let hasMarker = false;
  let boundarySeen = false;

  let pos = 0;
  while (pos < text.length) {
    const newline = text.indexOf('\n', pos);
    const lineEnd = newline === -1 ? text.length : newline + 1;
    const rawLine = text.slice(pos, lineEnd);
    pos = lineEnd;
    const hasNewline = rawLine.endsWith('\n');
    const content = hasNewline ? rawLine.slice(0, -1) : rawLine;
    const outsideFence = fence.inFence === null;
    for (const ch of content) fence.track(ch);

    const status = outsideFence ? markerStatus(content) : 'no';
    if (status === 'exact') {
      hasMarker = true;
      boundarySeen = true;
      fence.resetLine();
      continue;
    }
    if (status === 'hidden') {
      fence.resetLine();
      continue;
    }
    if (outsideFence && !hasNewline && status === 'prefix' && content.trim() !== '') {
      // Trailing partial marker at end of text: hold it hidden while streaming.
      fence.resetLine();
      continue;
    }

    if (!boundarySeen) before.push(rawLine);
    else after.push(rawLine);
    if (hasNewline) fence.newline();
    else fence.resetLine();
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
