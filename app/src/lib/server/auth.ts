import { createHash, timingSafeEqual } from 'node:crypto';

export const SESSION_COOKIE = 'agent_session';
const DEFAULT_DEV_TOKEN = 'dev-token-change-me';

export function expectedToken(): string {
  return process.env.PWA_AUTH_TOKEN || DEFAULT_DEV_TOKEN;
}

function safeEqual(a: string, b: string): boolean {
  const left = Buffer.from(a);
  const right = Buffer.from(b);
  if (left.length !== right.length) return false;
  return timingSafeEqual(left, right);
}

export function verifyRawToken(candidate: string): boolean {
  return safeEqual(candidate, expectedToken());
}

/** Cookie stores a derived opaque value, never the raw PWA_AUTH_TOKEN. */
export function sessionCookieValue(): string {
  return createHash('sha256').update(`${expectedToken()}:agent-blueprint-session`).digest('hex');
}

export function verifySessionCookie(value: string | undefined): boolean {
  if (!value) return false;
  return safeEqual(value, sessionCookieValue());
}
