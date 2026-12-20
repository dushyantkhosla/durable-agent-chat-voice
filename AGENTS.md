# AGENTS.md — working in this repo

Personal agent app: SvelteKit PWA (Chat + Voice) in `app/`, Python FastAPI/WebSocket
speech gateway in `voice-gateway/`, agent persona/rules in `workspace/`.
Domain terms: `GLOSSARY.md` (Spoken gist, Written answer, Continuation point,
Speech ownership, Voice contract). Specs/smoke reports: `docs/specs/`, `docs/reports/`.

## Canonical commands (from repo root)

| Task | Command |
|---|---|
| Dev (default) | `pnpm dev` (= `./scripts/dev.sh`) — host Vite hot-reload on first free port ≥5173 + compose `voice-gateway-dev` container (loopback `:8001`, bind-mounted gateway src with `--reload`). Dev data in `app/.dev-data`. |
| Prod deploy | `pnpm deploy` (= `./scripts/deploy.sh`) — `docker compose up -d --build` for the single root stack: `web` (Caddy) + `agent` + `voice-gateway` on external `agent-net` (pre-created by deploy.sh), config from the single root `.env`. |
| Stop prod | `docker compose stop` |
| Prod logs | `docker compose logs -f agent` / `voice-gateway` |

`pnpm`/`npm run` are interchangeable; the root `package.json` only holds shortcuts —
logic lives in `scripts/`. App deps belong in `app/package.json` (`cd app && npm ci` if
`node_modules` is incomplete).

## Run-mode rules

- **Dev is the default.** Test changes against the dev stack (`:5173` + `:8001`), not the
  prod containers. The prod compose containers (named `<agent-slug>` / `<agent-slug>-web` on `:3000`, from `AGENT_CONTAINER_PREFIX`)
  are a separate, long-running stack — don't recreate/restart them casually; `pnpm deploy`
  is the deliberate way to update them.
- **One `.env`** at the repo root configures agent + gateway (same `PWA_AUTH_TOKEN`).
  `voice-gateway/.env` exists only for the standalone/mock compose in that directory.
- `voice-gateway/compose.yaml` (+ `compose.standalone.yaml`) is standalone/mock dev only.
  Integrated prod/dev always go through the root `docker-compose.yml`
  (dev adds `compose.dev.yaml`).
- Never print secret values from `.env` files; reference variable names only.

## Tests

```bash
cd voice-gateway && uv run pytest          # gateway suite
node --experimental-strip-types --test app/tests/*.test.ts   # app unit tests (from repo root)
cd app && npm run check                    # svelte-check
```

Note: app tests that import `@sveltejs/kit` routes fail if `app/node_modules` is stale —
`cd app && npm ci` fixes it.

## Voice specifics

- Voice turns are submitted with a `[voice] ` tag; `workspace/soul.md` Voice turns rules make
  the model answer with a Spoken gist, a hidden `[[voice-detail]]` marker line, then the
  Written answer detail. Gateway (`voice-gateway/src/voice_gateway/spoken_reply.py`) speaks
  only the gist and owns sentence spans/Continuation point; app display parsers
  (`app/src/lib/voice-reply.ts`, `app/src/lib/voice/reply-display.ts`) hide the marker.
- Wire frames/constants are pinned in `contracts/voice-contract.json` — update it (and its
  contract tests on both sides) whenever frames, kinds, or the marker change.
- The marker inside fenced code is code content, not a boundary.
