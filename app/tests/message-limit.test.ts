// No-dependency test for the pure chat-message validator.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/message-limit.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_MESSAGE_CHARS,
  validateMessageContent
} from '../src/lib/server/message-limit.ts';

describe('validateMessageContent', () => {
  it('matches the voice gateway 12000-character text cap', () => {
    assert.equal(MAX_MESSAGE_CHARS, 12_000);
  });

  it('accepts content at the cap unchanged', () => {
    const content = 'a'.repeat(MAX_MESSAGE_CHARS);
    assert.deepEqual(validateMessageContent(content), { ok: true, content });
  });

  it('rejects over-limit content with a clear error and returns no content', () => {
    const result = validateMessageContent('a'.repeat(MAX_MESSAGE_CHARS + 1));
    assert.equal(result.ok, false);
    if (result.ok) return;
    assert.match(result.error, /too long/i);
    assert.match(result.error, /12000/);
    assert.equal('content' in result, false);
  });

  it('rejects empty, whitespace-only, and non-string content', () => {
    for (const raw of ['', '   \n\t ', undefined, null, 42, { text: 'hi' }]) {
      const result = validateMessageContent(raw);
      assert.equal(result.ok, false);
      if (!result.ok) assert.match(result.error, /required/i);
    }
  });
});
