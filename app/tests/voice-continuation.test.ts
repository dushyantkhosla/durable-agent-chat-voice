// No-dependency tests for passive voice-continuation transcript entries.
// Run from the repo root: node --experimental-strip-types --test app/tests/voice-continuation.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  VOICE_CONTINUATION_KIND,
  voiceContinuationEntryContent,
  voiceContinuationEntryText
} from '../src/lib/voice/continuation-entry.ts';

describe('voice continuation entry', () => {
  it('builds a display-only user entry with plain text and timestamp', () => {
    const content = voiceContinuationEntryContent('go on', 1234);
    assert.deepEqual(content, {
      kind: VOICE_CONTINUATION_KIND,
      data: { text: 'go on', timestamp: 1234 }
    });
  });

  it('extracts only valid voice-continuation entry text for display', () => {
    assert.equal(
      voiceContinuationEntryText({
        kind: VOICE_CONTINUATION_KIND,
        data: { text: 'keep reading', timestamp: 1 }
      }),
      'keep reading'
    );
    assert.equal(voiceContinuationEntryText({ kind: 'pi.user', data: { text: 'go on' } }), undefined);
    assert.equal(voiceContinuationEntryText({ kind: VOICE_CONTINUATION_KIND, data: { text: '  ' } }), undefined);
    assert.equal(voiceContinuationEntryText({ kind: VOICE_CONTINUATION_KIND, data: 'go on' }), undefined);
  });
});
