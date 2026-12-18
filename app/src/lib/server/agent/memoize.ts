/**
 * Memoize an async initializer, clearing the cached promise if it rejects so the next
 * call retries instead of replaying the failure. Concurrent callers share one in-flight
 * initialization. Mirrors the Python sandbox pool's getPool pattern in python.ts.
 */
export function memoizeRetryable<T>(initialize: () => Promise<T>): () => Promise<T> {
  let pending: Promise<T> | undefined;
  return () => {
    pending ??= initialize().catch((error) => {
      pending = undefined; // Let a later call retry instead of caching the failure.
      throw error;
    });
    return pending;
  };
}
