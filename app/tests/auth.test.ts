// No-dependency tests for the pure auth helpers.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/auth.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  SESSION_COOKIE,
  assertProductionToken,
  cookieSecure,
  sessionCookieValue,
  verifyRawToken,
  verifySessionCookie
} from '../src/lib/server/auth.ts';

const contract = JSON.parse(
  readFileSync(new URL('../../contracts/voice-contract.json', import.meta.url), 'utf8')
) as {
  session_cookie: {
    name: string;
    golden_vectors: Array<{ token: string; digest: string }>;
  };
};
const golden = contract.session_cookie.golden_vectors[0]!;

describe('assertProductionToken', () => {
  it('refuses production startup when PWA_AUTH_TOKEN is empty', () => {
    assert.throws(
      () => assertProductionToken({ NODE_ENV: 'production' }),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.match(error.message, /PWA_AUTH_TOKEN/);
        return true;
      }
    );
  });

  it('refuses production startup with the public default token', () => {
    assert.throws(
      () =>
        assertProductionToken({
          NODE_ENV: 'production',
          PWA_AUTH_TOKEN: 'dev-token-change-me'
        }),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.match(error.message, /PWA_AUTH_TOKEN/);
        assert.match(error.message, /dev-token-change-me/);
        return true;
      }
    );
  });

  it('allows production startup with a real token', () => {
    assert.doesNotThrow(() =>
      assertProductionToken({ NODE_ENV: 'production', PWA_AUTH_TOKEN: 'a-real-secret' })
    );
  });

  it('leaves non-production startup unchanged', () => {
    assert.doesNotThrow(() => assertProductionToken({ NODE_ENV: 'development' }));
    assert.doesNotThrow(() =>
      assertProductionToken({ NODE_ENV: 'development', PWA_AUTH_TOKEN: 'dev-token-change-me' })
    );
  });
});

const TOKEN = golden.token;
const TOKEN_COOKIE = golden.digest;
const savedEnv = { ...process.env };

function restoreEnv() {
  for (const key of ['NODE_ENV', 'PWA_AUTH_TOKEN', 'COOKIE_SECURE'] as const) {
    if (savedEnv[key] === undefined) delete process.env[key];
    else process.env[key] = savedEnv[key];
  }
}

describe('token verification', () => {
  beforeEach(() => {
    process.env.NODE_ENV = 'test';
    process.env.PWA_AUTH_TOKEN = TOKEN;
  });
  afterEach(restoreEnv);

  it('accepts the configured raw token', () => {
    assert.equal(verifyRawToken(TOKEN), true);
  });

  it('rejects wrong or differently sized raw tokens', () => {
    assert.equal(verifyRawToken('wrong-token'), false);
    assert.equal(verifyRawToken(`${TOKEN}!`), false);
    assert.equal(verifyRawToken(''), false);
  });

  it('derives the session cookie value from the token, never the raw token', () => {
    assert.equal(sessionCookieValue(), TOKEN_COOKIE);
    assert.notEqual(sessionCookieValue(), TOKEN);
    assert.equal(SESSION_COOKIE, contract.session_cookie.name);
  });

  it('accepts the derived session cookie and rejects raw or wrong cookies', () => {
    assert.equal(verifySessionCookie(TOKEN_COOKIE), true);
    assert.equal(verifySessionCookie(TOKEN), false);
    assert.equal(verifySessionCookie('deadbeef'), false);
    assert.equal(verifySessionCookie(undefined), false);
  });
});

describe('cookieSecure', () => {
  it('is true only when COOKIE_SECURE is exactly "true"', () => {
    assert.equal(cookieSecure({ COOKIE_SECURE: 'true' }), true);
    assert.equal(cookieSecure({}), false);
    assert.equal(cookieSecure({ COOKIE_SECURE: 'false' }), false);
    assert.equal(cookieSecure({ COOKIE_SECURE: '1' }), false);
  });
});
