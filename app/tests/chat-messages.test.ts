// Behavior tests for Chat message text helpers, including the `[voice] `
// user-turn tag hiding that stays unchanged with gist rendering.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/chat-messages.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { messageText, userMessageText } from '../src/lib/chat-messages.ts';

describe('chat message text', () => {
  it('reads string content and joins text blocks', () => {
    assert.equal(messageText({ role: 'assistant', content: 'hello' }), 'hello');
    assert.equal(
      messageText({
        role: 'assistant',
        content: [
          { type: 'text', text: 'a' },
          { type: 'thinking', thinking: 'x' },
          { type: 'text', text: 'b' }
        ]
      }),
      'a\nb'
    );
    assert.equal(messageText(undefined), '');
  });

  it('hides the voice turn tag on user messages', () => {
    assert.equal(
      userMessageText({ role: 'user', content: '[voice] what is this?' }),
      'what is this?'
    );
    assert.equal(userMessageText({ role: 'user', content: 'typed question' }), 'typed question');
  });
});
