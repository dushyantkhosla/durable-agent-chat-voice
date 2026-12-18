import { redirect, type Handle, type ServerInit } from '@sveltejs/kit';
import { SESSION_COOKIE, assertProductionToken, verifyRawToken, verifySessionCookie } from '$lib/server/auth';
import { getRuntime } from '$lib/server/agent/harness';

// SvelteKit adapter-node starts one Node process: validate auth configuration
// and initialize the singleton Pi Durable Harness before the server begins
// accepting requests.
export const init: ServerInit = async () => {
  assertProductionToken();
  await getRuntime();
};

const PUBLIC_EXACT = new Set(['/login', '/api/health', '/api/auth/login', '/manifest.json', '/sw.js']);
const PUBLIC_PREFIXES = ['/_app/', '/icons/'];

function isPublic(pathname: string): boolean {
  return PUBLIC_EXACT.has(pathname) || PUBLIC_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

export const handle: Handle = async ({ event, resolve }) => {
  const { pathname } = event.url;

  if (isPublic(pathname)) {
    event.locals.authenticated = false;
    return resolve(event);
  }

  const authorization = event.request.headers.get('authorization');
  const bearer = authorization?.toLowerCase().startsWith('bearer ')
    ? authorization.slice(7).trim()
    : undefined;
  const cookie = event.cookies.get(SESSION_COOKIE);
  const authenticated =
    (bearer !== undefined && verifyRawToken(bearer)) || verifySessionCookie(cookie);

  if (!authenticated) {
    if (pathname.startsWith('/api/')) {
      return new Response(JSON.stringify({ error: 'Unauthorized' }), {
        status: 401,
        headers: { 'content-type': 'application/json' }
      });
    }
    return redirect(302, `/login?next=${encodeURIComponent(pathname + event.url.search)}`);
  }

  event.locals.authenticated = true;
  return resolve(event);
};
