// Static behavior checks for the voice playback control surface.
// Run from the repo root (or app/):
// node --experimental-strip-types --test app/tests/voice-controls.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const sessionSource = readFileSync(
  new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
  'utf8'
);
const pageSource = readFileSync(new URL('../src/routes/voice/+page.svelte', import.meta.url), 'utf8');

describe('voice playback controls', () => {
  it('sends continue, pause and tap frames and tracks gateway playback state', () => {
    assert.match(sessionSource, /sendJson\(\{\s*type:\s*'continue'\s*\}\)/);
    assert.match(sessionSource, /sendJson\(\{\s*type:\s*'pause_playback'\s*\}\)/);
    assert.match(sessionSource, /sendJson\(\{\s*type:\s*'tap_sentence',/);
    assert.ok(sessionSource.includes("case 'playback_state':"));
    for (const field of [
      'continuationAvailable',
      'paused',
      'activeReplyId',
      'answers'
    ]) {
      assert.ok(sessionSource.includes(field), `missing session state ${field}`);
    }
    for (const method of ['continuePlayback', 'pausePlayback', 'tapSentence']) {
      assert.ok(sessionSource.includes(method), `missing session method ${method}`);
    }
  });

  it('wires Continue, pause and tappable answer sentences on the voice screen', () => {
    assert.match(pageSource, /session\.continuePlayback\(\)/);
    assert.match(pageSource, /session\.pausePlayback\(\)/);
    assert.match(pageSource, /session\.tapSentence\(/);
    assert.ok(pageSource.includes('Continue'));
    assert.ok(pageSource.includes('data-sentence-id'));
    assert.ok(pageSource.includes('session.continuationAvailable'));
  });
});
