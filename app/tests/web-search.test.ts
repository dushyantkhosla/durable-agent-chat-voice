// Behavior tests for the web_search tool: provider config resolution, result
// formatting, tag-stripping, and error surfacing — all through a mock fetch,
// never the live APIs. Run from the repo root (or app/):
// node --experimental-strip-types --test app/tests/web-search.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

const { createWebSearchTool, resolveSearchConfig } = await import(
  '../src/lib/server/agent/web-search.ts'
);

type ToolResult = { output: Array<{ type: string; text: string }>; isError?: boolean };

async function runTool(tool: unknown, args: Record<string, unknown>): Promise<ToolResult> {
  const t = tool as { execute: (a: unknown, api: unknown, ctx: unknown) => Promise<ToolResult> };
  return t.execute(args, undefined, undefined);
}

function mockFetch(body: unknown, { ok = true, status = 200 } = {}) {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const fetchFn = (async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    return {
      ok,
      status,
      json: async () => body,
      text: async () => (typeof body === 'string' ? body : JSON.stringify(body))
    };
  }) as unknown as typeof fetch;
  return { fetchFn, calls };
}

describe('resolveSearchConfig', () => {
  it('honors SEARCH_PROVIDER and falls back only when unset', () => {
    assert.equal(resolveSearchConfig({ SEARCH_PROVIDER: 'none', EXA_API_KEY: 'x' }), null);
    assert.equal(resolveSearchConfig({ SEARCH_PROVIDER: 'brave', EXA_API_KEY: 'x' }), null);
    assert.deepEqual(resolveSearchConfig({ SEARCH_PROVIDER: 'brave', BRAVE_API_KEY: 'b' }), {
      provider: 'brave',
      apiKey: 'b'
    });
    assert.deepEqual(resolveSearchConfig({ EXA_API_KEY: 'e', BRAVE_API_KEY: 'b' }), {
      provider: 'exa',
      apiKey: 'e'
    });
    assert.deepEqual(resolveSearchConfig({ BRAVE_API_KEY: 'b' }), {
      provider: 'brave',
      apiKey: 'b'
    });
    assert.equal(resolveSearchConfig({}), null);
  });
});

describe('web_search tool', () => {
  it('formats Exa results with highlights and clamps numResults', async () => {
    const { fetchFn, calls } = mockFetch({
      results: [
        {
          title: 'The Hunting Wives',
          url: 'https://en.wikipedia.org/wiki/The_Hunting_Wives',
          highlights: ['Renewed for a second season.', 'Premiered November 26, 2026.']
        }
      ]
    });
    const tool = createWebSearchTool({ provider: 'exa', apiKey: 'test-key' }, fetchFn);
    const result = await runTool(tool, { query: 'Hunting Wives seasons', numResults: 99 });
    assert.equal(result.isError, undefined);
    assert.match(result.output[0]!.text, /\[The Hunting Wives\]\(https:\/\/en\.wikipedia\.org/);
    assert.match(result.output[0]!.text, /Renewed for a second season\. Premiered November 26, 2026\./);
    const sent = JSON.parse(String(calls[0]!.init?.body)) as { numResults: number; type: string };
    assert.equal(sent.numResults, 10);
    assert.equal(sent.type, 'lite');
  });

  it('strips highlight markup from Brave snippets', async () => {
    const { fetchFn } = mockFetch({
      web: {
        results: [
          {
            title: 'Wikipedia',
            url: 'https://en.wikipedia.org/wiki/The_Hunting_Wives',
            description: 'Renewed for a <strong>second season</strong>, premiered 2026.'
          }
        ]
      }
    });
    const tool = createWebSearchTool({ provider: 'brave', apiKey: 'test-key' }, fetchFn);
    const result = await runTool(tool, { query: 'Hunting Wives' });
    assert.match(result.output[0]!.text, /Renewed for a second season, premiered 2026\./);
    assert.ok(!result.output[0]!.text.includes('<strong>'));
  });

  it('surfaces provider failures as error results without leaking the key', async () => {
    const { fetchFn } = mockFetch('upstream broke', { ok: false, status: 500 });
    const tool = createWebSearchTool({ provider: 'exa', apiKey: 'super-secret-key' }, fetchFn);
    const result = await runTool(tool, { query: 'anything' });
    assert.equal(result.isError, true);
    assert.match(result.output[0]!.text, /HTTP 500/);
    assert.ok(!result.output[0]!.text.includes('super-secret-key'));
  });

  it('rejects empty queries without calling the provider', async () => {
    const { fetchFn, calls } = mockFetch({});
    const tool = createWebSearchTool({ provider: 'exa', apiKey: 'test-key' }, fetchFn);
    const result = await runTool(tool, { query: '   ' });
    assert.equal(result.isError, true);
    assert.equal(calls.length, 0);
  });
});
