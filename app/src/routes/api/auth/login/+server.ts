import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import { SESSION_COOKIE, sessionCookieValue, verifyRawToken } from '$lib/server/auth';

export const POST: RequestHandler = async ({ request, cookies }) => {
  const body = (await request.json().catch(() => ({}))) as { token?: unknown };
  const token = typeof body.token === 'string' ? body.token.trim() : '';
  if (!verifyRawToken(token)) {
    return json({ error: 'Invalid access token' }, { status: 401 });
  }
  cookies.set(SESSION_COOKIE, sessionCookieValue(), {
    path: '/',
    httpOnly: true,
    sameSite: 'lax',
    maxAge: 60 * 60 * 24 * 30,
    secure: process.env.COOKIE_SECURE === 'true'
  });
  return json({ ok: true });
};
