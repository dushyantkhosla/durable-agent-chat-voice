import { defineTool } from '@earendil-works/pi-durable';
import { num, obj, opt, str } from '@earendil-works/pi-schema';

/* Web search tool: Exa by default, Brave when SEARCH_PROVIDER=brave.
 * Registered only when a provider key is configured (see resolveSearchConfig),
 * so deployments without a key simply don't offer it. Read-only, hence
 * replay-safe. Results are capped and snippet text tag-stripped so they stay
 * cheap context for the model. */

export type SearchProvider = 'exa' | 'brave';

export type SearchConfig = { provider: SearchProvider; apiKey: string };

type EnvLike = Record<string, string | undefined>;

export function resolveSearchConfig(env: EnvLike = process.env): SearchConfig | null {
  const chosen = (env.SEARCH_PROVIDER ?? '').trim().toLowerCase();
  if (chosen === 'none') return null;
  if (chosen === 'brave') {
    return env.BRAVE_API_KEY ? { provider: 'brave', apiKey: env.BRAVE_API_KEY } : null;
  }
  if (chosen === 'exa' || chosen === '') {
    if (env.EXA_API_KEY) return { provider: 'exa', apiKey: env.EXA_API_KEY };
    if (chosen === '' && env.BRAVE_API_KEY) return { provider: 'brave', apiKey: env.BRAVE_API_KEY };
  }
  return null;
}

export type SearchResult = { title: string; url: string; snippet: string };

const MAX_SNIPPET_CHARS = 300;

function cleanSnippet(text: string): string {
  return text
    .replace(/<[^>]*>/g, ' ')
    .replace(/\s+/g, ' ')
    .replace(/\s+([.,!?;:])/g, '$1')
    .trim()
    .slice(0, MAX_SNIPPET_CHARS);
}

function clampCount(value: number | undefined): number {
  if (value === undefined || !Number.isFinite(value)) return 5;
  return Math.min(10, Math.max(1, Math.floor(value)));
}

export function formatSearchResults(query: string, results: SearchResult[]): string {
  if (results.length === 0) return `No results for "${query}".`;
  const lines = results.map((result, index) => {
    const title = result.title.trim() || result.url;
    const snippet = result.snippet ? ` — ${result.snippet}` : '';
    return `${index + 1}. [${title}](${result.url})${snippet}`;
  });
  return `Search results for "${query}":\n${lines.join('\n')}`;
}

type FetchFn = typeof fetch;

async function searchExa(
  query: string,
  count: number,
  apiKey: string,
  fetchFn: FetchFn
): Promise<SearchResult[]> {
  const response = await fetchFn('https://api.exa.ai/search', {
    method: 'POST',
    headers: { Authorization: `Bearer ${apiKey}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      query,
      type: 'lite',
      numResults: count,
      contents: { highlights: true }
    }),
    signal: AbortSignal.timeout(15_000)
  });
  if (!response.ok) {
    throw new Error(`Exa search failed (HTTP ${response.status}): ${(await response.text()).slice(0, 200)}`);
  }
  const data = (await response.json()) as {
    results?: Array<{ title?: string; url?: string; highlights?: string[] }>;
  };
  return (data.results ?? []).map((item) => ({
    title: item.title ?? '',
    url: item.url ?? '',
    snippet: cleanSnippet((item.highlights ?? []).join(' '))
  }));
}

async function searchBrave(
  query: string,
  count: number,
  apiKey: string,
  fetchFn: FetchFn
): Promise<SearchResult[]> {
  const url = `https://api.search.brave.com/res/v1/web/search?${new URLSearchParams({ q: query, count: String(count) })}`;
  const response = await fetchFn(url, {
    headers: { 'X-Subscription-Token': apiKey, Accept: 'application/json' },
    signal: AbortSignal.timeout(15_000)
  });
  if (!response.ok) {
    throw new Error(
      `Brave search failed (HTTP ${response.status}): ${(await response.text()).slice(0, 200)}`
    );
  }
  const data = (await response.json()) as {
    web?: { results?: Array<{ title?: string; url?: string; description?: string }> };
  };
  return (data.web?.results ?? []).map((item) => ({
    title: item.title ?? '',
    url: item.url ?? '',
    snippet: cleanSnippet(item.description ?? '')
  }));
}

export function createWebSearchTool(
  config: SearchConfig | null = resolveSearchConfig(),
  fetchFn: FetchFn = fetch
) {
  if (!config) return null;
  const { provider, apiKey } = config;
  return defineTool({
    name: 'web_search',
    description:
      'Search the web and return the top results (title, URL, snippet) for a query. Use this instead of curling a search engine through bash. Returns snippets only, not full page text; fetch a promising URL with curl/read for detail.',
    parameters: obj({
      query: str({ description: 'The search query.' }),
      numResults: opt(num({ description: 'Max results to return (default 5, max 10).' }))
    }),
    outputLimits: { maxBytes: 256 * 1024, maxLines: 1000 },
    replay: 'safe',
    callers: ['model'],
    execute: async (args) => {
      const query = args.query.trim();
      if (!query) {
        return { output: [{ type: 'text' as const, text: 'web_search: query is empty.' }], isError: true };
      }
      const count = clampCount(args.numResults);
      try {
        const results =
          provider === 'exa'
            ? await searchExa(query, count, apiKey, fetchFn)
            : await searchBrave(query, count, apiKey, fetchFn);
        return { output: [{ type: 'text' as const, text: formatSearchResults(query, results) }] };
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        return { output: [{ type: 'text' as const, text: `web_search error: ${message}` }], isError: true };
      }
    }
  });
}
