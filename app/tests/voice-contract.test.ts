// Conformance tests for the cross-runtime Voice contract artifact.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/voice-contract.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { SESSION_COOKIE, sessionCookieValue } from '../src/lib/server/auth.ts';

type GoldenVector = { token: string; digest: string };

type VoiceContract = {
  session_cookie: {
    name: string;
    derivation_suffix: string;
    golden_vectors: GoldenVector[];
  };
};

const contract = JSON.parse(
  readFileSync(new URL('../../contracts/voice-contract.json', import.meta.url), 'utf8')
) as VoiceContract;

const savedToken = process.env.PWA_AUTH_TOKEN;

function restoreToken(): void {
  if (savedToken === undefined) delete process.env.PWA_AUTH_TOKEN;
  else process.env.PWA_AUTH_TOKEN = savedToken;
}

describe('voice contract: session cookie', () => {
  it('uses the contract cookie name', () => {
    assert.equal(SESSION_COOKIE, contract.session_cookie.name);
  });

  it('pins derivation suffix with non-empty golden vectors', () => {
    assert.ok(contract.session_cookie.derivation_suffix.length > 0);
    assert.ok(contract.session_cookie.golden_vectors.length >= 2);
  });

  for (const vector of contract.session_cookie.golden_vectors) {
    it(`derives the expected digest for ${vector.token}`, () => {
      process.env.PWA_AUTH_TOKEN = vector.token;
      try {
        assert.equal(sessionCookieValue(), vector.digest);
      } finally {
        restoreToken();
      }
    });
  }
});
