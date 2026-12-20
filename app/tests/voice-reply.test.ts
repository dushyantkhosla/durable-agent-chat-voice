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
});
