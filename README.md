# Lean Unix-Style Personal Agent Blueprint

A small, production-minded personal agent built on
[`@earendil-works/pi-durable`](https://www.npmjs.com/package/@earendil-works/pi-durable).
Clone it, specialize it with configuration, skills, and a thin child Dockerfile, and keep the core
harness unchanged.

- **One thing well:** a durable conversational agent with tools in `/workspace`, three-tier memory,
  a PWA chat UI, and generated artifacts.
- **Single process owns storage:** the SvelteKit adapter-node server and Pi Durable Harness run in
  the same Node process and open `/data/agent.sqlite` exactly once.
- **Batteries included from Pi Durable:** append-only `entries()`, compaction/reset, native
  `whenBusy: "followUp" | "steer"` queueing, durable documents/tasks, and crash recovery.
- **No framework bloat:** the Pi Durable glue layer is four small TypeScript files under
  `app/src/lib/server/agent/`.

## Elevator pitch

Yes — the shipped `workspace/soul.md` configures this as a **lean, general-purpose personal
agent**. (`SPECIALIZING.md` shows how to narrow it later; that specialization is not active
by default.)

> It's a tiny, self-hosted personal agent that lives in a single Docker container — you talk
> or type to it through an installable web app, and it actually *does* things: writes and runs
> code, creates files and reports you can download, remembers what matters about you across
> conversations, and survives crashes without losing its place. It can even teach itself new
> tricks by writing its own scripts and skills. And because it's model-agnostic and Unix-style
> simple, you can swap the underlying AI (OpenAI, Claude, DeepSeek…) or specialize it for one
> job — like CV tailoring — without touching the core engine.

What backs that up:

- **Durable by design** — Built on Pi Durable: one process owns a SQLite store, with
  append-only history, crash recovery, compaction, conversation forking, and follow-up/steer
  queueing while it's busy.
- **Chat + voice, one brain** — A PWA chat UI and a push-to-talk voice mode (via a separate
  speech gateway) share the same conversation and memory, with barge-in and spoken-style short
  replies for voice turns.
- **Real tools, not just chat** — File read/write/edit and shell confined to `/workspace`, plus
  two sandboxes for ad-hoc code: a durable JavaScript sandbox and a Python sandbox. Output goes
  to a browsable Artifacts drawer.
- **Three-tier memory** — The immutable transcript (source of truth), timestamped full-text
  search over past conversations, and a small "hot" profile it curates automatically —
  silently remembering durable facts (name, timezone, preferences, ongoing projects) and
  forgetting what's superseded.
- **Self-extending** — Drop an executable in `/workspace/bin/` plus a skill description and
  it's available on the next turn, no restart. Heavier extensions are just a reload away.
- **Lean and private** — Four small TypeScript glue files, token auth, non-root container, no
  host credentials. It's meant to run on your own machine and stay there.

The honest caveats: it's single-process by design (no replicas against the same database),
the Python sandbox has no third-party packages or network, and voice needs the optional
gateway service running — text chat works without it.

## Quickstart

Requirements: Docker with Compose v2. (No host Node.js needed for Docker use.)

```bash
cp .env.example .env
# Edit .env: set PWA_AUTH_TOKEN and the API key for your MODEL_PROVIDER/MODEL_ID
# (single root .env configures agent + voice-gateway; deploy.sh pre-creates agent-net/volumes)
docker compose up -d --build   # or the pnpm shortcut: pnpm deploy
docker compose logs -f agent
```

`pnpm dev` / `pnpm deploy` (or `npm run dev` / `npm run deploy`) are thin shortcuts defined in the
root `package.json`: `dev` runs `./scripts/dev.sh` (below), `deploy` runs `./scripts/deploy.sh`
(this same compose up, with an `.env` presence check).

When ready, the log prints the local URL:

```text
[agent] Assistant ready — model openai/gpt-4o-mini
[agent] open http://localhost:3000
Listening on http://0.0.0.0:3000
```

Open **http://localhost:3000**, enter the `PWA_AUTH_TOKEN` from `.env`, and choose **Chat** or **Voice** on
the landing page. Both modes share the same selected Pi Durable conversation and hot memory; the first
conversation is created automatically. Chat (`/chat`) is the text-only PWA with sidebar, transcript,
memory, and artifacts. Voice (`/voice`) is a minimal push-to-talk voice screen — the microphone is only open
while you hold the talk button or Space; the
[Voice Gateway](#voice-gateway) service is part of the same compose stack above.

```bash
# Stop / start / rebuild
docker compose stop
docker compose start
docker compose up -d --build

# Health check
curl -fsS http://localhost:3000/api/health

# Follow logs
docker compose logs -f agent
```

> **Bind-mount permissions:** the container runs as non-root `agent` with UID/GID `1000`.
> If your host user has a different UID and the agent cannot write `/workspace/artifacts` or
> `/workspace/bin`, run `sudo chown -R 1000:1000 workspace` (or run Compose with a matching user).

### Local development without Docker

For hot-reload work on the PWA, agent, and `/voice` screen without rebuilding images, run the helper
script from the repo root (this is the default way to run the app locally):

```bash
pnpm dev        # equivalent: ./scripts/dev.sh
```

It reads `.env` from the repo root, picks the first free port from `5173`, stores dev data in
`app/.dev-data`, starts a dedicated loopback-only `voice-gateway-dev` container on port `8001` (root
compose + `compose.dev.yaml`, bind-mounted gateway source with auto-reload) that points at the host
dev server, and runs Vite dev. Open the printed `http://localhost:<port>` URL.
Vite proxies only `/voice` WebSocket upgrades to the dev gateway.

To run only the SvelteKit dev server manually:

```bash
cd app
npm install
PWA_AUTH_TOKEN=dev-token-change-me \
MODEL_PROVIDER=openai \
MODEL_ID=gpt-4o-mini \
OPENAI_API_KEY=sk-... \
WORKSPACE_DIR=../workspace \
DATA_DIR=/tmp/agent-data \
npm run dev
```

Then open http://localhost:5173. For a production-style check: `npm run check && npm run build && npm start`.

## Repository layout

```text
.
├── Dockerfile                      # Slim node:22-slim base image, non-root agent, essential CLIs only
├── Dockerfile.specialized.example  # Child image example: Python + uv + RenderCV for an HR agent
├── docker-compose.yml              # web (Caddy :3000) + agent + voice-gateway on external agent-net; one .env
├── compose.dev.yaml                # Dev override (bind-mounted gateway src, --reload) used by scripts/dev.sh
├── package.json                    # pnpm/npm shortcuts only: `dev` and `deploy` -> scripts/
├── scripts/                        # dev.sh (hot-reload stack) and deploy.sh (compose up -d --build)
├── Caddyfile                       # Serves the PWA/API and proxies /voice WebSocket upgrades to voice-gateway
├── voice-gateway/                  # Speech microservice (VAD/STT/TTS WebSocket), built as the root compose voice-gateway service; own compose.yaml is standalone/mock only
├── .env.example                    # Token, port, agent name, model, API keys
├── README.md
├── SPECIALIZING.md                 # Step-by-step Career/HR agent specialization guide
├── workspace/                      # Mounted at /workspace
│   ├── soul.md                     # Persona, rules, self-extension and memory conventions
│   ├── skills/example-skill/SKILL.md
│   ├── bin/word-count              # Executable scripts; /workspace/bin is on PATH
│   ├── extensions/                 # Auto-loaded Pi Durable extensions (*.ts / *.js)
│   └── artifacts/                  # Generated outputs, browsable/downloadable in the PWA
└── app/                            # SvelteKit PWA + BFF
    ├── src/lib/server/agent/
    │   ├── harness.ts              # Singleton Harness, core extension, shutdown, conversation helpers
    │   ├── python.ts               # `python` tool: Monty (Rust) Python sandbox, /workspace mount
    │   ├── python-format.ts        # Pure Monty result/error formatting helpers (unit-tested)
    │   ├── discovery.ts            # Per-turn scan of soul.md, skills/*/SKILL.md, bin/
    │   ├── prompt-assembly.ts      # Per-render section adapters: one discovery scan and shared prompt budget
    │   ├── memory.ts               # Three-tier memory + remember/forget/search_history
    │   └── loader.ts               # Loads workspace/extensions/*.ts with jiti
    ├── src/routes/                 # Landing (/), Chat (/chat), Voice (/voice), login, API + SSE endpoints
    ├── src/lib/voice/voice-session.svelte.ts    # Voice WebSocket, capture, VAD status, epoch-safe PCM playback
    ├── src/lib/components/VoiceWaveform.svelte  # Audio-level-driven user/assistant waveform
    ├── src/lib/components/ui/      # shadcn-svelte-style components (bits-ui + Tailwind)
    └── static/                     # manifest.json, service worker, icons, voice-pcm-worklet.js
```

## Architecture

```text
Browser PWA (SvelteKit + Tailwind + shadcn-svelte, installable)
   │  httpOnly session cookie / Bearer token
   │  REST + SSE (/api/conversations/:id/stream)
   ▼
SvelteKit adapter-node — one Node process :3000
   ├─ hooks.server.ts: init singleton Harness, token gate
   ├─ BFF routes: conversations, messages, fork, abort, compact, memory, artifacts
   └─ Pi Durable Harness (sole owner of /data/agent.sqlite)
        ├─ CodingTools (read/write/edit/bash) via NodeExecutionEnv({ cwd: /workspace })
        ├─ codemode (QuickJS JS sandbox; scripts call tools.*) + python (Monty sandbox)
        ├─ agent-core extension: soul + discovery + current_state + memory tools
        ├─ search_history: SQLite FTS5 cache over immutable entries()
        └─ workspace/extensions/*.ts loaded at startup with jiti
   │
   ├── /workspace  (soul.md, skills, bin on PATH, extensions, artifacts)
   └── /data       (agent.sqlite + history.sqlite FTS cache, Docker volume)
```

### Single-process ownership (important)

Pi Durable's SQLite store is owned by **one process at a time** and sleep deadlines depend on a
consistent clock. Do not run multiple replicas, a separate worker container, or an external cron
process against the same `/data` volume. The BFF and Harness share one Node process; `SIGTERM` /
`SIGINT` and `reload_harness` close storage cleanly before exit.

### Lean Pi Durable glue layer

- **`harness.ts`** opens `openNodeSqliteStorage("/data/agent.sqlite")`, registers `CodingTools` plus
  the `agent-core` extension, loads workspace extensions, resumes interrupted work with
  `harness.resume()`, and handles graceful shutdown. Tools execute through
  `NodeExecutionEnv({ cwd: "/workspace" })` with `/workspace/bin` on `PATH`.
- **`discovery.ts`** scans on every model turn (sections are re-rendered before each request):
  - `/workspace/soul.md` → `<soul>`
  - `/workspace/skills/*/SKILL.md` → YAML frontmatter `name` + `description` only (progressive
    disclosure) in `<available_tools_and_skills>`
  - executable files in `/workspace/bin/` → listed in `<available_tools_and_skills>`
  New scripts/skills are therefore visible on the next turn, even after compaction or in a new
  conversation.
- **`memory.ts`** implements three-tier memory:
  1. **Immutable event log (source of truth):** Pi Durable's append-only `entries()` transcript.
     Compaction changes only the model view; raw history stays untouched.
  2. **Timestamped search:** `search_history` (replay-safe) incrementally indexes entries into a
     separate SQLite FTS5 file (`/data/history.sqlite`) and returns snippets with ISO timestamps,
     conversation IDs, and entry pointers. Supports optional `conversationId`, `since`, and `limit`.
  3. **Hot current state:** a typed Pi Durable `defineDoc` document (`agent.memory`) edited by
     `remember` / `forget` and injected every turn as `<current_state>`. The agent curates it
     automatically: each turn it silently saves durable profile facts it learned (preferred name,
     location/timezone, languages, communication preferences, lasting likes/dislikes, volunteered
     accessibility/dietary/health constraints, ongoing projects/goals) and skips one-off requests,
     transient state, guesses, and secrets. `remember` upserts — reusing an existing `[id]` corrects
     that item in place, re-saving identical text only touches its timestamp, and over 50 items the
     least-recently-updated entries are evicted. Event details stay in the transcript, never in memory.
- **`loader.ts`** imports `/workspace/extensions/*.ts|js` at startup and installs their default
  export(s) into the Pi Durable `ExtensionRegistry`.
- **Code sandboxes:** `codemode` (installed in `harness.ts` via
  `createCodemodeExtension`) runs model-written JavaScript in a QuickJS/WASM sandbox whose only
  capability is calling the conversation's tools (`await tools.<name>(args)`); Pi Durable journals
  results so a script resumes after a restart without re-running finished calls, and
  `store()`/`load()` keep JSON values per conversation. `python` (`python.ts`) runs a complete
  Python script per call in a [Monty](https://github.com/pydantic/monty) sandbox (Python 3.15
  subset in Rust, worker subprocesses, no CPython in the image): stateless between calls, with
  `/workspace` mounted read-write at `/workspace`, memory/time limits, and printed output plus the
  trailing expression returned to the model. Monty has no third-party packages or network — real
  Python libraries still belong in a specialized child image (see `Dockerfile.specialized.example`)
  reached via `bash` scripts.

### Self-extension

1. **Zero-restart path (preferred):** when the agent writes a reusable script in
   `/workspace/bin/<name>` and `chmod +x` it, it also writes
   `/workspace/skills/<name>/SKILL.md` with `name`/`description` frontmatter. Discovery exposes both
   on the next turn.
2. **Native extensions (restart):** add `/workspace/extensions/<name>.ts` that default-exports
   `defineExtension({...})`, then call the `reload_harness` tool. The harness flushes and closes
   storage, exits 0, and Docker (`restart: unless-stopped`) restarts it with the new extension.
   Durable runs resume from their last checkpoint.

### Replay safety

Read-only tools (`search_history`, `list_artifacts`, plus the built-in read helpers) are declared
`replay: "safe"` so an interrupted call may rerun after a crash, as is `codemode` (its results are
journaled, so replay reattaches to finished nested calls instead of repeating them). Side-effecting
tools (`bash`, `write`, `edit`, `remember`, `forget`, `reload_harness`, and `python` — Monty runs
are stateless per call and write through the `/workspace` mount) stay on the default unsafe replay
policy so interrupted effects are not blindly repeated.

### Concurrency and scheduling

- Submitting while busy uses Pi Durable's native `conversation.submit(..., { whenBusy })`: **Follow-up**
  queues for the next run; **Steer** joins the running turn after the current tool round.
- Durable sleeps/deadlines and tasks are Pi Durable's native mechanisms; no external cron daemon.

## PWA and API surface

- **Installable PWA:** `manifest.json`, service worker (`/sw.js`), 192/512 icons, standalone display.
- **Auth:** `PWA_AUTH_TOKEN` validated in `hooks.server.ts`. Production startup refuses an unset,
  empty, or default (`dev-token-change-me`) token. `POST /api/auth/login` sets an httpOnly,
  sameSite=lax cookie containing a SHA-256-derived session value (never the raw token). API clients
  may instead send `Authorization: Bearer <PWA_AUTH_TOKEN>`. `/api/health` is public for healthchecks.
- **Network exposure:** Compose publishes the web port on loopback (`127.0.0.1`) by default. Set
  `HOST_BIND=0.0.0.0` only when deliberately exposing the service with a real token and TLS.
- **UI:** `/` landing page choosing Chat or Voice; `/chat` streams assistant text and reasoning, tool-call
  status/output, markdown + code rendering, conversation sidebar with new/switch/fork, compaction and
  hot-memory status, queue-mode selector, stop button, and an Artifacts drawer with open/download;
  `/voice` is a minimal centered-waveform push-to-talk voice screen (mic open only while holding) with a
  “What I've learnt about you” hot-memory dialog; spoken replies follow the Voice turns rules in
  `workspace/soul.md`.
- **Endpoints:**
  - `GET /api/health`
  - `POST /api/auth/login`, `POST /api/auth/logout`
  - `GET|POST /api/conversations`
  - `GET /api/conversations/:id`
  - `GET /api/conversations/:id/stream` (SSE)
  - `POST /api/conversations/:id/messages` (`content`, `whenBusy`, `requestId`)
  - `POST /api/conversations/:id/fork`, `/abort`, `/compact`
  - `GET /api/memory`
  - `GET /api/artifacts`, `GET /api/artifacts/*path`

Example API usage:

```bash
TOKEN=dev-token-change-me
curl -fsS http://localhost:3000/api/health

CID=$(curl -fsS -X POST -H "Authorization: Bearer $TOKEN" \
  http://localhost:3000/api/conversations | jq -r .id)

curl -fsS -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -d '{"content":"List your tools and then create /workspace/artifacts/hello.md with a short greeting."}' \
  "http://localhost:3000/api/conversations/$CID/messages"
```

## Operations guide

- **Config changes:** edit `.env`, then `docker compose up -d` to recreate with new env. Rotating
  `PWA_AUTH_TOKEN` invalidates existing browser sessions.
- **Extensions reload:** call `reload_harness` from chat, or `docker compose restart agent`.
- **Health:** Compose healthcheck hits `/api/health` every 10s (`start_period: 20s`).
- **Logs:** `docker compose logs -f agent`; Pi Durable non-fatal reports and extension load errors are
  logged with `[pi-durable]` / `[agent]` prefixes.
- **Backup:** stop the service, then archive the named volume (single owner while stopped):
  ```bash
  docker compose stop agent
  docker run --rm -v agent-blueprint_agent_data:/data -v "$PWD":/backup alpine \
    tar czf /backup/agent-data-$(date +%F).tgz -C /data .
  docker compose start agent
  ```
  Adjust the volume name if your Compose project name differs (`docker volume ls`).
- **Reset everything:** `docker compose down -v` removes the SQLite data volume and the voice-gateway
  model cache volume (models re-download on next start).
- **Voice gateway:** logs via `docker compose logs -f voice-gateway`; health is internal-only at
  `voice-gateway:8000/healthz` (no host port in prod). In dev, the gateway container is
  `voice-gateway-dev` on loopback `:8001` and is not part of the prod project state.
- **Artifacts:** files in `/workspace/artifacts` are on the host bind mount and downloadable from the
  Artifacts drawer. They are not stored in SQLite.
- **Soul/skills:** edits to `soul.md` (read-only mount) and `skills/*/SKILL.md` are picked up on the
  next model turn; no restart required for markdown/skills/scripts.
- **Security:** keep the service on localhost or behind an authenticated TLS reverse proxy. Set
  `COOKIE_SECURE=true` when serving over HTTPS. The agent shell runs inside the container as `agent`
  with file tools rooted at `/workspace`; do not mount Docker sockets or host credentials.
- **Troubleshooting no model / 401 from provider:** check `docker compose logs agent`, confirm
  `MODEL_PROVIDER`/`MODEL_ID` exist in the pi-ai catalog and the matching API key is set in `.env`.
  If no model is configured, runs end with `runFailure.reason = no_model` and the UI shows it.

## Voice Gateway

Optional voice input/output is built into this PWA at **http://localhost:3000** as a dedicated Voice mode.
The landing page at `/` lets you choose **Chat** (`/chat`, text only) or **Voice** (`/voice`, minimal
push-to-talk voice screen: hold the talk button or Space to speak, release to send, and the microphone is
closed whenever you are not holding it). Both use the same selected Pi Durable conversation, so voice turns
appear in the Chat transcript, hot memory updates automatically, and the existing Memory and Artifacts views
keep working. The Voice screen shows an audio-driven waveguide for whoever is speaking (user mic vs
assistant playback), handles barge-in, and lists hot memory behind the single “What I've learnt about you”
button. An empty idle conversation shows a few voice-friendly starter chips that submit a spoken-style turn
and speak the reply. Voice turns are marked `[voice]` (hidden in Chat) so `workspace/soul.md`'s **Voice turns** rules
make the agent reply with a **Spoken gist**, a `[[voice-detail]]` boundary line on its own line, and a
**Written answer detail** section. The gateway speaks only the plain-prose gist, hides the marker, and keeps
the detail silent in the stored transcript for the voice screen and for later resumption when the user asks
to go on (“go on”/“continue”, the Continue control, or tapping a sentence); it also enforces a generous
per-turn spoken-word ceiling as a backstop, offering “Want me to go on?” when the ceiling is reached.

The speech backend is a separate `uv`/FastAPI microservice in
[`voice-gateway/`](./voice-gateway/README.md), with its own Dockerfile and no access to the
SQLite store, but it now runs as a service in the **root** compose file (single root `.env`, managed
`agent-net` network — `docker compose up -d --build` starts everything). In the integrated stack,
Caddy (`web`, host port `${PORT:-3000}`) serves the PWA/API/SSE and the `/voice` page from
`agent:3000`, and proxies `/voice` WebSocket upgrades over `agent-net` to `voice-gateway:8000`;
neither backend publishes a host port. The gateway's own `compose.yaml` remains for standalone
mock development only.

If the voice backend is not running, the PWA still works normally for text. The gateway also keeps its own
standalone page for mock/development use; see the [Voice Gateway README](./voice-gateway/README.md) for
native macOS, mock, and standalone commands.

Automatic profile memory is agent-side: `workspace/soul.md` tells the agent to curate durable facts every
turn without being asked, and `remember` upserts by id. Its pure list helpers can be checked with:

```bash
node --experimental-strip-types --test app/tests/memory-list.test.ts
```

## Specializing

See [`SPECIALIZING.md`](./SPECIALIZING.md) for a complete walkthrough that turns this blueprint into
a narrow Career/HR CV-tailoring agent using only a domain `soul.md`, a `cv-tailor` skill, a read-only
base CV mount, and `Dockerfile.specialized.example`.
