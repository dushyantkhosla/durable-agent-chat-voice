import { createHash, timingSafeEqual } from 'node:crypto';

export const SESSION_COOKIE = 'agent_session';
const DEFAULT_DEV_TOKEN = 'dev-token-change-me';

/** Refuse to run with a missing or public default token in production. */
export function assertProductionToken(env: Record<string, string | undefined> = process.env): void {
  if (env.NODE_ENV !== 'production') return;
  const token = env.PWA_AUTH_TOKEN;
  if (!token || token === DEFAULT_DEV_TOKEN) {
    throw new Error(
      'Refusing to start in production: PWA_AUTH_TOKEN must be set to a secret value ' +
        '(it is empty or still the public default "dev-token-change-me").'
    );
  }
}

export function expectedToken(): string {
  return process.env.PWA_AUTH_TOKEN || DEFAULT_DEV_TOKEN;
}

/** Session cookies get Secure only when the operator opts in for HTTPS. */
export function cookieSecure(env: Record<string, string | undefined> = process.env): boolean {
  return env.COOKIE_SECURE === 'true';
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

/**
 * Cookie stores a derived opaque value, never the raw PWA_AUTH_TOKEN.
 * Lockstep pair with voice-gateway/src/voice_gateway/server.py: both use the
 * `agent_session` cookie name and the `:agent-blueprint-session` hash suffix.
 */
export function sessionCookieValue(): string {
  return createHash('sha256').update(`${expectedToken()}:agent-blueprint-session`).digest('hex');
}

export function verifySessionCookie(value: string | undefined): boolean {
  if (!value) return false;
  return safeEqual(value, sessionCookieValue());
}
