// Behavior tests for the pure Written answer display helper used by the voice
// screen. Run from the repo root (or app/):
// node --experimental-strip-types --test app/tests/voice-reply-display.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  VOICE_DETAIL_MARKER,
  buildVoiceAnswerView,
  parseVoiceAnswer,
  type VoiceSentenceSpan
} from '../src/lib/voice/reply-display.ts';

function span(id: number, raw: string, text: string, section: 'gist' | 'detail'): VoiceSentenceSpan {
  const raw_start = raw.indexOf(text);
  assert.ok(raw_start >= 0, `fixture text not found: ${text}`);
  return { id, raw_start, raw_end: raw_start + text.length, section };
}

describe('Written answer display: marker hiding and gist lead', () => {
  it('hides the boundary marker and splits gist lead from detail', () => {
    const raw = `The fix is in. Tests pass.\n${VOICE_DETAIL_MARKER}\nI changed \`/workspace/parser.py\`.\n\nMore detail.`;
    const parsed = parseVoiceAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => section.section),
      ['gist', 'detail']
    );
    assert.equal(parsed.sections[0]!.text, 'The fix is in. Tests pass.');
    assert.equal(parsed.sections[1]!.text, 'I changed `/workspace/parser.py`.\n\nMore detail.');
    assert.ok(!parsed.masked.includes(VOICE_DETAIL_MARKER));
    assert.equal(parsed.masked.length, raw.length);
  });

  it('renders markerless replies as a single gist section', () => {
    const raw = 'Just a plain answer. Nothing hidden.';
    const parsed = parseVoiceAnswer(raw);
    assert.equal(parsed.hasMarker, false);
    assert.deepEqual(
      parsed.sections.map((section) => section.section),
      ['gist']
    );
    assert.equal(parsed.sections[0]!.text, raw);
  });

  it('ignores markers inside fenced code and hides later marker lines', () => {
    const raw = `Before.\n\`\`\`\n${VOICE_DETAIL_MARKER}\ncode\n\`\`\`\nAfter.\n${VOICE_DETAIL_MARKER}\nDetail.`;
    const parsed = parseVoiceAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.equal(parsed.sections[0]!.section, 'gist');
    assert.match(parsed.sections[0]!.text, /^Before\./);
    assert.match(parsed.sections[0]!.text, /After\.$/);
    assert.equal(parsed.sections[1]!.text, 'Detail.');
    // Only the marker inside the code fence remains (it is code content).
    assert.equal(parsed.masked.indexOf(VOICE_DETAIL_MARKER), raw.indexOf(VOICE_DETAIL_MARKER));
    assert.equal(parsed.masked.lastIndexOf(VOICE_DETAIL_MARKER), raw.indexOf(VOICE_DETAIL_MARKER));
  });

  it('handles CRLF and padded marker lines', () => {
    const raw = `Gist here.\r\n  ${VOICE_DETAIL_MARKER}  \r\nDetail here.`;
    const parsed = parseVoiceAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [
        ['gist', 'Gist here.'],
        ['detail', 'Detail here.']
      ]
    );
    assert.ok(!parsed.masked.includes(VOICE_DETAIL_MARKER));
  });

  it('hides a trailing partial marker while streaming', () => {
    const streaming = parseVoiceAnswer('Gist line.\n[[voice-', { streaming: true });
    assert.deepEqual(
      streaming.sections.map((section) => [section.section, section.text]),
      [['gist', 'Gist line.']]
    );
    assert.ok(!streaming.masked.includes('[[voice-'));

    const inline = parseVoiceAnswer('Use [[voice-detail]] literally.', { streaming: true });
    assert.equal(inline.hasMarker, false);
    assert.equal(inline.sections[0]!.text, 'Use [[voice-detail]] literally.');
  });

  it('hides stray [[voice]] tag lines while keeping offsets', () => {
    const raw = `[[voice]]\nGist here.\n${VOICE_DETAIL_MARKER}\n[[voice]]\nDetail here.`;
    const parsed = parseVoiceAnswer(raw);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [
        ['gist', 'Gist here.'],
        ['detail', 'Detail here.']
      ]
    );
    assert.equal(parsed.masked.length, raw.length);
    assert.ok(!parsed.masked.includes('[[voice'));
  });

  it('treats a marker-first reply as detail only', () => {
    const parsed = parseVoiceAnswer(`${VOICE_DETAIL_MARKER}\nDetail only.`);
    assert.equal(parsed.hasMarker, true);
    assert.deepEqual(
      parsed.sections.map((section) => [section.section, section.text]),
      [['detail', 'Detail only.']]
    );
  });
});

describe('Written answer display: gateway sentence spans and highlight', () => {
  const raw = `First gist sentence. Second gist sentence.\n${VOICE_DETAIL_MARKER}\nDetail sentence one. Detail sentence two.`;
  const sentences: VoiceSentenceSpan[] = [
    span(0, raw, 'First gist sentence.', 'gist'),
    span(1, raw, 'Second gist sentence.', 'gist'),
    span(2, raw, 'Detail sentence one.', 'detail'),
    span(3, raw, 'Detail sentence two.', 'detail')
  ];

  it('highlights only the active gateway sentence span', () => {
    const view = buildVoiceAnswerView(raw, sentences, 1);
    assert.deepEqual(
      view.sections.map((section) => section.section),
      ['gist', 'detail']
    );
    const active = view.sections.flatMap((section) => section.pieces).filter((piece) => piece.active);
    assert.equal(active.length, 1);
    assert.equal(active[0]!.sentenceId, 1);
    assert.equal(active[0]!.text, 'Second gist sentence.');
    const text = view.sections.flatMap((section) => section.pieces.map((piece) => piece.text)).join('');
    assert.ok(!text.includes(VOICE_DETAIL_MARKER));
  });

  it('highlights a detail sentence when playback resumes into the detail', () => {
    const view = buildVoiceAnswerView(raw, sentences, 3);
    const detail = view.sections.find((section) => section.section === 'detail')!;
    const active = detail.pieces.filter((piece) => piece.active);
    assert.equal(active.length, 1);
    assert.equal(active[0]!.sentenceId, 3);
    assert.equal(active[0]!.text, 'Detail sentence two.');
    assert.equal(
      view.sections.find((section) => section.section === 'gist')!.pieces.some((piece) => piece.active),
      false
    );
  });

  it('keeps trailing streamed text unsegmented until the gateway sends a span', () => {
    const streamingRaw = `Gist. \n${VOICE_DETAIL_MARKER}\nDetail one. Still streaming detail`;
    const view = buildVoiceAnswerView(
      streamingRaw,
      [span(0, streamingRaw, 'Gist.', 'gist'), span(1, streamingRaw, 'Detail one.', 'detail')],
      null,
      { streaming: true }
    );
    const detail = view.sections.find((section) => section.section === 'detail')!;
    const tail = detail.pieces.filter((piece) => piece.sentenceId === null);
    assert.equal(tail.length, 1);
    assert.equal(tail[0]!.text, ' Still streaming detail');
    assert.equal(detail.pieces.filter((piece) => piece.sentenceId === 1).length, 1);
  });
});
