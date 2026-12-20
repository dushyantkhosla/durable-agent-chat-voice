import { mkdirSync } from 'node:fs';
import { CollectString, Monty } from '@pydantic/monty';
import { MountDir } from '@pydantic/monty/node';
import { defineTool } from '@earendil-works/pi-durable';
import { obj, str } from '@earendil-works/pi-schema';
import { WORKSPACE_DIR } from '../artifacts';
import { formatMontyError, formatPythonValue } from './python-format';

/* Python execution: model-written Python 3.15 (subset) in a Monty (Rust) sandbox, the
 * Python counterpart of the QuickJS `codemode` tool. Unlike codemode it is stateless per
 * call and not replay-journaled (see the tool description), so it keeps the default
 * unsafe replay policy: a rerun after a crash must not blindly repeat mount writes. */

const MAX_MEMORY_BYTES = 128_000_000;
const MAX_FEED_SECS = 60;
const MAX_PRINT_BYTES = 1_048_576; // 1 MiB of print() output per call.
const WRITE_BYTES_LIMIT = 64 * 1024 * 1024; // Per call, through the /workspace mount.

let poolPromise: Promise<Monty> | undefined;

function getPool(): Promise<Monty> {
  poolPromise ??= Monty.create({ minProcesses: 1, maxProcesses: 4, checkoutTimeout: 30 }).catch((error) => {
    poolPromise = undefined; // Let a later call retry instead of caching the failure.
    throw error;
  });
  return poolPromise;
}

/** Release the Monty worker pool. Called from harness shutdown; safe to call repeatedly. */
export async function closePythonPool(): Promise<void> {
  const pending = poolPromise;
  poolPromise = undefined;
  if (!pending) return;
  const pool = await pending.catch(() => undefined);
  await pool?.close().catch(() => undefined);
}

export function createPythonTool() {
  return defineTool({
    name: 'python',
    description:
      'Run Python code in the Monty sandbox (a Python 3.15 subset written in Rust) and return everything it printed, plus the value of its trailing expression. Stateless: variables and imports from earlier calls do not persist, so send one complete script per call. Use print() for output. /workspace is mounted read-write at /workspace and is the working directory, so open()/pathlib read and write real workspace files (put deliverables in /workspace/artifacts); nothing outside /workspace is reachable — paths like /tmp or /app are not mounted and raise PermissionError, they are not OS-permission problems to debug. Only /workspace/artifacts, /workspace/bin, /workspace/extensions, and /workspace/skills persist across container recreation; files written elsewhere under /workspace are lost on redeploy. No network, environment variables, or third-party packages (no pandas/numpy/requests); the sandbox stdlib subset — the modules available in this deployment are: re, json, csv, math, statistics, datetime, pathlib, collections, itertools, base64, binascii, hashlib, random, decimal, dataclasses, typing, tomllib, os, sys, time, functools, bisect, fnmatch, copy, stat, keyword, unicodedata, asyncio, annotationlib, colorsys. If a stdlib module is not in that list, assume it is unavailable and reach for the listed ones instead (e.g. parse markup with `re` and plain string ops); likewise stick to common `open()`/`pathlib` arguments and decode bytes explicitly when you need control over decoding. Failures return the Python traceback as an error result: read it, fix the script, and call again.',
    parameters: obj({
      code: str({ description: 'Complete Python source to run in the sandbox.' })
    }),
    outputLimits: { maxBytes: 4 * 1024 * 1024, maxLines: 100_000 },
    // Like codemode: the model calls it, scripts/tools do not nest it.
    callers: ['model'],
    // No `replay: "safe"`: default unsafe replay, because the mount makes runs side-effecting
    // and Monty execution is not journaled for deterministic replay like QuickJS codemode.
    execute: async (args) => {
      const code = args.code.trim();
      if (!code) throw new Error('python: code is empty.');

      const printed = new CollectString(MAX_PRINT_BYTES);
      let mount: MountDir | undefined;
      let session: Awaited<ReturnType<Monty['checkout']>> | undefined;
      try {
        mkdirSync(WORKSPACE_DIR, { recursive: true });
        mount = new MountDir({
          hostPath: WORKSPACE_DIR,
          virtualPath: '/workspace',
          mode: 'read-write',
          writeBytesLimit: WRITE_BYTES_LIMIT
        });
        const pool = await getPool();
        session = await pool.checkout({
          limits: { maxMemory: MAX_MEMORY_BYTES, maxFeedDurationSecs: MAX_FEED_SECS }
        });
        const value = await session.feedRun(code, { mount, printCallback: printed, cwd: '/workspace' });
        const rendered = formatPythonValue(value);
        const text = [printed.output.trimEnd(), rendered].filter(Boolean).join('\n') || '(no output)';
        return { output: [{ type: 'text' as const, text }] };
      } catch (error) {
        const text = [printed.output.trimEnd(), `Python error:\n${formatMontyError(error)}`]
          .filter(Boolean)
          .join('\n');
        return { output: [{ type: 'text' as const, text }], isError: true };
      } finally {
        await session?.close().catch(() => undefined);
        mount?.close();
      }
    }
  });
}
