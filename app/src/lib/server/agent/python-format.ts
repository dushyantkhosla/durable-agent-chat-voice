// Pure formatting helpers for Monty (Python sandbox) results.
// Kept dependency-free so they can be unit-tested with node --experimental-strip-types,
// like memory-list.ts. Monty's JS binding converts Python values on the way out:
// dict -> Map, set -> Set, bytes -> Buffer, tuple -> Array, int -> number | BigInt.

function convert(value: unknown, seen: Set<object>): unknown {
  if (typeof value === 'bigint') return value.toString();
  if (value === null || typeof value !== 'object') return value;
  if (seen.has(value)) return '[circular]';
  seen.add(value);
  try {
    if (value instanceof Map) {
      const out: Record<string, unknown> = {};
      for (const [k, v] of value) out[String(k)] = convert(v, seen);
      return out;
    }
    if (value instanceof Set) return [...value].map((v) => convert(v, seen));
    if (Array.isArray(value)) return value.map((v) => convert(v, seen));
    return value;
  } finally {
    seen.delete(value);
  }
}

/** Render a `feedRun` trailing-expression value as model-facing text. Empty for None/no value. */
export function formatPythonValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') {
    return String(value);
  }
  if (value instanceof Uint8Array) {
    // Python bytes: show the text when it decodes cleanly, else just the size.
    try {
      return new TextDecoder('utf-8', { fatal: true }).decode(value);
    } catch {
      return `[${value.byteLength} bytes]`;
    }
  }
  try {
    return JSON.stringify(convert(value, new Set()));
  } catch {
    return String(value);
  }
}

/** Render a Monty error for the model: preferred traceback display, else message. */
export function formatMontyError(error: unknown): string {
  const candidate = error as { display?: unknown; message?: unknown } | null;
  if (candidate && typeof candidate.display === 'function') {
    try {
      const text = (candidate.display as (format: string) => unknown).call(candidate, 'traceback');
      if (typeof text === 'string' && text) return text;
    } catch {
      // Fall through to the message below.
    }
  }
  if (error instanceof Error) return error.message;
  return String(error);
}
