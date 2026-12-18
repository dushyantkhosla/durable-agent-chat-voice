// No-dependency tests for the pure auth helpers.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/auth.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { assertProductionToken } from '../src/lib/server/auth.ts';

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
