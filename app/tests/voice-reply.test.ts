// Behavior tests for parsing a Written answer into its Spoken gist lead
// paragraph and detail section. The marker is hidden at render time only; the
// stored text keeps it.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/voice-reply.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { splitVoiceReply } from '../src/lib/voice-reply.ts';

describe('splitVoiceReply', () => {
  it('leaves markerless replies exactly as they are', () => {
    const raw = 'Plain answer with **markdown**.\n\n- one\n- two';
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, raw);
  });

  it('splits the first marker line into spoken gist and detail', () => {
    const raw = 'I fixed it. Tests pass.\n[[voice-detail]]\nI changed `parser.py`.';
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'I fixed it. Tests pass.');
    assert.equal(sections.detail, 'I changed `parser.py`.');
  });

  it('treats a marker inside fenced code as code content, not a boundary', () => {
    const raw = [
      'Before the code.',
      '```markdown',
      '[[voice-detail]]',
      'still code',
      '```',
      'After the code.',
      '[[voice-detail]]',
      'Detail text.'
    ].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(
      sections.gist,
      [
        'Before the code.',
        '```markdown',
        '[[voice-detail]]',
        'still code',
        '```',
        'After the code.'
      ].join('\n')
    );
    assert.equal(sections.detail, 'Detail text.');
  });

  it('is markerless when the only marker sits inside a code fence', () => {
    const raw = ['Before.', '```', '[[voice-detail]]', '```', 'After.'].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, raw);
  });

  it('hides later marker lines after the boundary', () => {
    const raw = [
      'Gist one.',
      '[[voice-detail]]',
      'Detail one.',
      '[[voice-detail]]',
      'Detail two.'
    ].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Gist one.');
    assert.equal(sections.detail, 'Detail one.\nDetail two.');
  });

  it('hides marker lines and has no gist when the marker comes first', () => {
    const raw = [
      '[[voice-detail]]',
      'First detail.',
      '  [[voice-detail]]  ',
      'Second detail.'
    ].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'First detail.\nSecond detail.');
  });

  it('drops a trailing partial marker at end of text while streaming', () => {
    const sections = splitVoiceReply('All done here.\n[[voice-det');
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'All done here.\n');
  });

  it('keeps a partial marker that ended with a newline as ordinary text', () => {
    const raw = 'All done here.\n[[voice-det\nNext line.';
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.detail, raw);
  });

  it('hides stray [[voice]] tag lines without treating them as a boundary', () => {
    const raw = ['[[voice]]', 'Gist.', '[[voice-detail]]', '[[voice]]', 'Detail.'].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Gist.');
    assert.equal(sections.detail, 'Detail.');
  });

  it('hides stray [[voice]] tag lines in markerless replies', () => {
    const raw = ['[[voice]]', 'Plain answer.'].join('\n');
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, false);
    assert.equal(sections.gist, null);
    assert.equal(sections.detail, 'Plain answer.');
  });

  it('treats a trailing full marker line at end of text as a boundary', () => {
    const sections = splitVoiceReply('All done here.\n[[voice-detail]]');
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'All done here.');
    assert.equal(sections.detail, '');
  });

  it('accepts CRLF and surrounding whitespace on a marker line', () => {
    const raw = 'Spoken gist here.\r\n  [[voice-detail]]  \r\nDetail sentence here.';
    const sections = splitVoiceReply(raw);
    assert.equal(sections.hasMarker, true);
    assert.equal(sections.gist, 'Spoken gist here.');
    assert.equal(sections.detail, 'Detail sentence here.');
  });
});
