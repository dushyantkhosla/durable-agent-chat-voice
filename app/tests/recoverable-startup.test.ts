// No-dependency test for retryable initialization backing the Harness runtime.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/recoverable-startup.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { memoizeRetryable } from '../src/lib/server/agent/memoize.ts';

describe('memoizeRetryable', () => {
  it('retries after a failed initialization and caches a successful one', async () => {
    let attempts = 0;
    let failure: Error | undefined = new Error('database is locked');
    const getRuntime = memoizeRetryable(async () => {
      attempts += 1;
      if (failure) throw failure;
      return { ready: true };
    });

    // Ongoing failure: every call reports failure (health stays not-ready), no cached rejection error reused.
    await assert.rejects(getRuntime(), /database is locked/);
    const first = failure;
    failure = new Error('database is still locked');
    const secondError = await getRuntime().then(
      () => undefined,
      (error) => error
    );
    assert.equal(attempts, 2);
    assert.ok(secondError instanceof Error && secondError !== first, 'later call retries initialization');

    // Cause clears: next call succeeds without a restart.
    failure = undefined;
    assert.deepEqual(await getRuntime(), { ready: true });
    assert.equal(attempts, 3);

    // Success is still cached: no further initialization.
    assert.deepEqual(await getRuntime(), { ready: true });
    assert.equal(attempts, 3);
  });

  it('initializes exactly once under concurrent first calls', async () => {
    let attempts = 0;
    const value = { ready: true };
    let resolveInit!: (runtime: typeof value) => void;
    const pending = new Promise<typeof value>((resolve) => {
      resolveInit = resolve;
    });
    const getRuntime = memoizeRetryable(() => {
      attempts += 1;
      return pending;
    });

    const results = Promise.all([getRuntime(), getRuntime(), getRuntime()]);
    assert.equal(attempts, 1, 'only one initialization started');
    resolveInit(value);
    assert.deepEqual(await results, [value, value, value]);
    assert.equal(attempts, 1);
  });
});
