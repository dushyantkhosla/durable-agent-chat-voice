// Pure display model for a voice reply's Written answer.
//
// Used by the voice screen alongside app/src/lib/voice-reply.ts (Chat's
// gist/detail split): hides the internal [[voice-detail]] marker lines while
// preserving raw offsets, splits the Spoken gist lead from the detail body, and
// maps gateway-provided sentence spans onto display pieces without
// re-segmenting the text client-side. The marker constant is shared so the two
// renderers cannot drift.

import { VOICE_DETAIL_MARKER } from '../voice-reply.ts';

export { VOICE_DETAIL_MARKER };

export type VoiceSentenceSection = 'gist' | 'detail';

export type VoiceSentenceSpan = {
  id: number;
  raw_start: number;
  raw_end: number;
  section: VoiceSentenceSection;
};

export type VoiceAnswerSection = {
  section: VoiceSentenceSection;
  start: number;
  end: number;
  text: string;
};

export type ParsedVoiceAnswer = {
  hasMarker: boolean;
  /** Raw text with hidden marker lines blanked in place (same length). */
  masked: string;
  sections: VoiceAnswerSection[];
};

export type VoiceDisplayPiece = {
  text: string;
  sentenceId: number | null;
  active: boolean;
};

export type VoiceDisplaySection = {
  section: VoiceSentenceSection;
  pieces: VoiceDisplayPiece[];
};

export type VoiceAnswerView = {
  hasMarker: boolean;
  sections: VoiceDisplaySection[];
};

type Fence = { char: string; length: number };

function fenceOpener(line: string): Fence | null {
  const match = line.match(/^[ \t]{0,3}(`{3,}|~{3,})/);
  if (!match) return null;
  const run = match[1]!;
  return { char: run[0]!, length: run.length };
}

function isFenceCloser(line: string, fence: Fence): boolean {
  const trimmed = line.replace(/\r$/, '');
  const escaped = fence.char === '`' ? '`' : '~';
  return new RegExp(`^[ \\t]{0,3}${escaped}{${fence.length},}[ \\t]*$`).test(trimmed);
}

const VOICE_TAG_LINE = '[[voice]]';

function markerStatus(line: string): 'exact' | 'hidden' | 'prefix' | 'no' {
  let index = 0;
  while (index < line.length && (line[index] === ' ' || line[index] === '\t')) index++;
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
    /^[ \t\r]*$/.test(rest.slice(VOICE_DETAIL_MARKER.length))
  ) {
    return 'exact';
  }
  if (
    rest.startsWith(VOICE_TAG_LINE) &&
    /^[ \t\r]*$/.test(rest.slice(VOICE_TAG_LINE.length))
  ) {
    return 'hidden';
  }
  return 'no';
}

function maskLine(chars: string[], start: number, end: number): void {
  for (let index = start; index < end; index++) {
    if (chars[index] !== '\r' && chars[index] !== '\n') chars[index] = ' ';
  }
}

function trimRange(
  masked: string,
  start: number,
  end: number
): { start: number; end: number } {
  while (start < end && /\s/.test(masked[start]!)) start++;
  while (end > start && /\s/.test(masked[end - 1]!)) end--;
  return { start, end };
}

export function parseVoiceAnswer(
  raw: string,
  options: { streaming?: boolean } = {}
): ParsedVoiceAnswer {
  const chars = raw.split('');
  const streaming = options.streaming === true;
  let hasMarker = false;
  let gistEnd: number | null = null;
  let detailStart: number | null = null;
  let inFence: Fence | null = null;

  let index = 0;
  while (index < raw.length) {
    const newline = raw.indexOf('\n', index);
    const next = newline === -1 ? raw.length : newline + 1;
    const full = raw.slice(index, next);
    const hasNewline = full.endsWith('\n');
    const line = hasNewline ? full.slice(0, -1) : full;

    if (inFence) {
      if (isFenceCloser(line, inFence)) inFence = null;
    } else {
      const opener = fenceOpener(line);
      if (opener) {
        inFence = opener;
      } else {
        const status = markerStatus(line);
        if (status === 'exact') {
          if (!hasMarker) {
            hasMarker = true;
            gistEnd = index;
            detailStart = next;
          }
          maskLine(chars, index, index + line.length);
        } else if (status === 'hidden') {
          maskLine(chars, index, index + line.length);
        } else if (status === 'prefix' && !hasNewline && (streaming || line.trim().length > 0)) {
          // A trailing partial marker line is held, never shown.
          maskLine(chars, index, index + line.length);
        }
      }
    }
    index = next;
  }

  const masked = chars.join('');
  const sections: VoiceAnswerSection[] = [];
  if (hasMarker && gistEnd !== null && detailStart !== null) {
    const gist = trimRange(masked, 0, gistEnd);
    if (gist.start < gist.end) {
      sections.push({
        section: 'gist',
        start: gist.start,
        end: gist.end,
        text: masked.slice(gist.start, gist.end)
      });
    }
    const detail = trimRange(masked, detailStart, raw.length);
    if (detail.start < detail.end) {
      sections.push({
        section: 'detail',
        start: detail.start,
        end: detail.end,
        text: masked.slice(detail.start, detail.end)
      });
    }
  } else {
    const gist = trimRange(masked, 0, raw.length);
    if (gist.start < gist.end) {
      sections.push({
        section: 'gist',
        start: gist.start,
        end: gist.end,
        text: masked.slice(gist.start, gist.end)
      });
    }
  }

  return { hasMarker, masked, sections };
}

export function buildVoiceAnswerView(
  raw: string,
  sentences: VoiceSentenceSpan[],
  activeSentenceId: number | null,
  options: { streaming?: boolean } = {}
): VoiceAnswerView {
  const parsed = parseVoiceAnswer(raw, options);
  const sections: VoiceDisplaySection[] = parsed.sections.map((section) => {
    const spans = sentences
      .filter(
        (span) =>
          span.section === section.section &&
          span.raw_end > section.start &&
          span.raw_start < section.end
      )
      .sort((left, right) => left.raw_start - right.raw_start);
    const pieces: VoiceDisplayPiece[] = [];
    let cursor = section.start;
    for (const span of spans) {
      const start = Math.max(cursor, span.raw_start);
      const end = Math.min(section.end, span.raw_end);
      if (start >= end) continue;
      if (start > cursor) {
        pieces.push({
          text: parsed.masked.slice(cursor, start),
          sentenceId: null,
          active: false
        });
      }
      pieces.push({
        text: parsed.masked.slice(start, end),
        sentenceId: span.id,
        active: span.id === activeSentenceId
      });
      cursor = end;
    }
    if (cursor < section.end) {
      pieces.push({
        text: parsed.masked.slice(cursor, section.end),
        sentenceId: null,
        active: false
      });
    }
    return { section: section.section, pieces };
  });
  return { hasMarker: parsed.hasMarker, sections };
}
