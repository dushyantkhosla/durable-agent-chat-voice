# Voice Gateway

A self-hosted speech backend for an existing **Pi Durable** agent:

```text
Browser mic ──16 kHz PCM──► VAD ──► Parakeet STT ──► finalized transcript
                                                         │
                                              Pi Durable REST + SSE
                                                         │
Browser speaker ◄──24 kHz PCM── Kokoro TTS ◄── sanitized sentence chunks
```

In the integrated Docker setup, **the Pi Durable PWA on `http://127.0.0.1:3000` is the only user-facing
app**. A landing page lets the user choose **Chat** (`/chat`, the existing text PWA) or **Voice** (`/voice`,
a minimal centered-waveform voice screen). Both modes use the same selected Pi Durable conversation, so
voice turns appear in the Chat transcript, hot memory updates automatically, and the Memory and Artifacts
views keep working. A Caddy front door on port 3000 serves the PWA and `/voice` page from the agent, and
proxies `/voice` WebSocket upgrades to this gateway. The gateway has no host-published port and no separate
UI in that mode.

The gateway still owns no database and no conversation state across restarts; Pi Durable remains the sole
owner of SQLite, sessions, runs, tools, and durable memory. Its standalone browser page remains available
for gateway-only development and the `--mock-agent` loop (see below).

## What is in the box

- **FastAPI + WebSocket `/voice`** carrying JSON control frames and binary PCM16 audio.
- **VAD:** Silero via ONNX Runtime, run frame-by-frame at 16 kHz; pre-roll, speech confirmation, silence
  hangover, and push-to-talk force-end.
- **STT:** NVIDIA Parakeet (`mlx-audio` on Apple Silicon, `onnx-asr` in Docker).
- **TTS:** Kokoro-82M (`mlx-audio` on Apple Silicon, `kokoro-onnx` in Docker), streaming 24 kHz PCM.
- **Pi Durable bridge:** existing REST + SSE API only. No direct SQLite access and no Pi Durable code needed
  for HTTP operation. An optional `socat` Compose profile exposes the same API over a Unix socket.
- **Barge-in:** browser audio flush, TTS cancellation, and an immediate Pi Durable abort by default;
  cooperative `whenBusy: "steer"` is configurable.
- **Text sanitizer + sentence chunker:** fenced code becomes “I've written the code in the transcript.”,
  Markdown/URLs/paths/raw JSON are summarized or removed, and sentences are synthesized as they complete.
- **Slow-tool cue:** one “Working on that…” per voice turn after a configurable no-text delay.
- **Spoken reply contract:** voice-originated transcripts are submitted with a leading `[voice] ` tag (hidden
  in the Chat transcript) so `workspace/soul.md`'s **Voice turns** rules make the agent answer with a
  **Spoken gist**, a `[[voice-detail]]` boundary line, and a **Written answer detail** section. The gateway
  speaks only the plain-prose gist, hides the marker, keeps the detail silent in the transcript for the
  voice screen, and can resume stored detail from a Continuation point when asked to go on (“go on”, the
  Continue control, or a sentence tap) without a new model turn. A generous per-turn `MAX_SPOKEN_WORDS`
  ceiling is the gateway's backstop: past it, further prose stays silent and one fallback offer
  (“Want me to go on?”) is spoken.
- **Integrated voice UI:** the Pi Durable PWA's `/voice` route: a minimal centered animated waveform driven
  by real mic level and TTS playback level (distinct user/assistant styles), push-to-talk only (mic open
  only while the talk button or Space is held), a single **What I've learnt about you** hot-memory button,
  WebAudio playback with epoch-safe flush, and reconnect sync. Voice turns appear in the shared Chat
  transcript, memory, and artifacts.
- **Standalone dev UI:** the gateway's own page (`static/index.html`) with picker, Voice/Text tabs, and
  transcript is kept for gateway-only mock/development use; it is not exposed by the integrated Compose
  stack.
- **`--mock-agent`:** deterministic standalone agent with automatic fact extraction, retrieval, streaming,
  abort/steer, and a simulated slow tool so the whole loop can be tested without Pi Durable.

Automatic memory curation lives in the **agent**, not here. With the updated Pi Durable `soul.md` and
`remember` tool, the agent notices and saves durable profile facts (for example a name, location, or
allergy) without being asked. The gateway only submits transcripts to the selected conversation, so voice
and text share the same memory.

## Quick start — native macOS (Apple Silicon)

Prerequisites: `uv`, a running Pi Durable, a browser with microphone access, and network access on the
first run to download model weights. The shell Python does not matter; `uv` manages Python 3.12.

```bash
cd voice-gateway
cp .env.example .env
# Edit .env:
#   PI_DURABLE_URL=http://127.0.0.1:3000
#   PWA_AUTH_TOKEN=<the PWA_AUTH_TOKEN of that Pi Durable>
#   TTS_VOICE=af_heart          # optional Kokoro voice
uv sync --extra mlx --extra dev
uv run voice-gateway
```

This native command starts the gateway's standalone development page on **http://127.0.0.1:8000**, with
Pi Durable's PWA still at `http://127.0.0.1:3000`. For the single-app experience on port 3000 (landing page
with Chat and Voice modes, shared conversation/hot memory/artifacts), use the Docker Compose setup below.

The first voice turn downloads the selected Parakeet/Kokoro weights and loads them; later starts reuse the
cache in `~/.cache/voice-gateway` (or `MODEL_CACHE_DIR`). Text-only turns do not need STT or TTS. The exact
model repositories are listed under [Models](#models-and-caching).

### Standalone mock loop

No Pi Durable instance or API key is needed:

```bash
cd voice-gateway
uv sync --extra mlx --extra dev     # or --extra onnx on Linux
uv run voice-gateway --mock-agent
```

Try this flow:

1. **Text:** `Hi, my name is Dara. I live in Lisbon and I'm allergic to peanuts.`
2. **Text:** `Where do I live, and what am I allergic to?` → answers from the facts it extracted.
3. **Voice:** hold Space and introduce yourself; release when done. The mock agent replies with streamed
   text and speech.
4. **Voice barge-in:** while it is speaking, hold Space and ask a new question; playback stops
   immediately and the new turn is processed.
5. Say or type a slow request such as `Take your time and think` (or introduce a new fact) to hear the
   one-per-turn “Working on that…” cue while the simulated tool runs for `MOCK_TOOL_DELAY` seconds
   (default 2.2).

Mock facts live only in that gateway process. They are intentionally not durable; Pi Durable's memory is.

## Quick start — Docker Compose with Pi Durable

The integrated stack is the **root** `docker-compose.yml`, which now includes the
`voice-gateway` service (single root `.env`; `agent-net`/model volumes are external, pre-created by `scripts/deploy.sh`):

```bash
# From the repository root:
cp .env.example .env   # set PWA_AUTH_TOKEN + provider key/model
docker compose up -d --build
docker compose logs -f voice-gateway
```

`PI_DURABLE_URL` defaults to `http://agent:3000` inside that project. The gateway-only
`compose.yaml` in this directory remains for standalone/mock development (it joins the
same `agent-net` and reads this directory's own `.env`, whose `PWA_AUTH_TOKEN` must match
the root one):

```bash
docker network create agent-net 2>/dev/null || true
cp .env.example .env   # standalone only: set PWA_AUTH_TOKEN to match the root .env
docker compose up -d --build
```

Open **http://127.0.0.1:3000**, sign in as usual, and use the **Voice off** toggle above the message
composer. It turns into **Voice on** and shows push-to-talk, hands-free, and status controls. Hold **Space**
(or the talk button) to speak. The user transcript and assistant reply appear in the existing PWA
conversation; **Memory** and **Artifacts** remain in the same header. There is no separate page or host port
for the gateway in this setup.

The root Compose file starts a Caddy `web` service on host port `${PORT:-3000}` (default 3000). Caddy
proxies `/voice` to `voice-gateway:8000` and all other paths to the Pi Durable agent, so the browser sees a
single origin and uses `ws://127.0.0.1:3000/voice` through the proxy. The agent and gateway containers are
only reachable on `agent-net`; host port 8000 is not opened.

```bash
# PWA + API health (through Caddy):
curl -fsS http://127.0.0.1:3000/api/health | jq

# Gateway health from inside the shared network:
docker exec agent-web wget -qO- http://voice-gateway:8000/api/health | jq

# From the repository root (integrated stack is the root compose project):
docker compose ps
docker compose restart voice-gateway
docker compose stop voice-gateway   # stop voice backend; PWA/text stays on 3000
```

If the voice backend is stopped, the PWA still works for text and the voice control reports that voice is
unavailable; start the gateway again and toggle Voice off/on to reconnect.

Pi Durable started from this repository's root Compose file joins `agent-net` automatically and keeps that
attachment across restarts and recreations. If you are connecting a separately managed Pi Durable container
with a different name, set `PI_DURABLE_URL=http://<name>:3000` in the root `.env` (or `voice-gateway/.env`
when standalone) and attach it once with
`docker network connect agent-net <name>` (and reconnect it after recreating that external container).

### Docker mock loop

The normal gateway Compose file publishes no host port, so use the standalone UI override to verify the
ONNX CPU stack without a Pi Durable agent:

```bash
cd voice-gateway
cp .env.example .env
MOCK_AGENT=true docker compose -f compose.yaml -f compose.standalone.yaml up -d --build
# or set MOCK_AGENT=true (and optionally MOCK_TOOL_DELAY=0.2) in .env
```

Open the standalone gateway page at **http://127.0.0.1:8000** (loopback only). This override is for
gateway-only development/mock testing; the integrated PWA at `:3000` does not use it.

```bash
curl -fsS http://127.0.0.1:8000/api/health | jq '.engines'
docker compose -f compose.yaml -f compose.standalone.yaml logs -f voice-gateway
docker compose -f compose.yaml -f compose.standalone.yaml down
```

### Unix domain socket transport

`PI_DURABLE_SOCKET` makes the same REST/SSE client speak HTTP over a mounted Unix socket. Pi Durable only
listens on TCP, so the Compose file includes a tiny optional `socat` sidecar that exposes it on a shared
volume:

```bash
# Integrated stack (root compose; root .env carries PWA_AUTH_TOKEN etc.):
PI_DURABLE_SOCKET=/run/pi-durable/pi.sock docker compose --profile socket up -d
docker compose ps                         # includes voice-gateway-pi-socket
# Standalone equivalent: same command in this directory with this compose.yaml.
```

The gateway then uses `/run/pi-durable/pi.sock`; no request uses TCP between the gateway and Pi Durable.
`socat` forwards to the agent service (`agent:3000` in the root compose, `agent-blueprint:3000` in the
standalone file) on `agent-net`. Nothing in Pi Durable is modified. For a different container name,
adjust the proxy's `TCP:` target in the relevant compose file.

To use an existing socket server instead of the sidecar, mount it at the configured path and leave the
profile off.

## Using the UI

### Integrated PWA on port 3000

The Pi Durable PWA remains the single app, now split into three auth-protected routes:

- **`/` landing:** choose **Chat** or **Voice**. Both use the conversation stored in
  `localStorage` (`agent.selectedConversation`), otherwise the latest conversation, otherwise a newly
  created one.
- **`/chat`:** the existing text-only PWA with sidebar, searchable transcript, Markdown rendering, Memory
  dialog, Artifacts drawer, queue-mode controls, and auth; all voice controls are removed. Text turns are
  never spoken.
- **`/voice`:** intentionally minimal: a centered animated waveform, a subtle Home link, the single
  **What I've learnt about you** button, and a **Hold to talk** push-to-talk control. Entering from the
  landing click connects `/voice?conversation_id=<id>` but does not open the microphone or listen by
  itself: hold the talk button or Space to capture, pause freely while holding, and release to send. The
  microphone is opened on press and closed on release, so it is never hot while idle. The waveform is
  driven by the real mic level and playback level, with distinct user/assistant colors and motion, calm
  idle/processing states, and `prefers-reduced-motion` support. Holding to talk while the assistant is
  speaking triggers the normal barge-in. While the conversation is empty and idle, three short voice-friendly
  starter chips appear; tapping one submits it through the gateway `say` frame as a spoken-style voice turn
  and speaks the reply. Microphone denial and gateway outages show a clear message and a retry action.
- **Memory button:** opens a dialog that refreshes `GET /api/memory` when opened and after voice turns,
  listing each hot-memory id and text (or a useful empty state).
- **Leaving Voice:** navigating home/to Chat, closing the tab, or signing out closes the WebSocket, stops
  playback, and releases the microphone without aborting the Pi Durable run. Voice turns land in the shared
  conversation and show up in Chat, Memory, and Artifacts.
- **Second tabs:** only one live voice connection is allowed per conversation. A second voice tab shows
  the gateway's `conversation_in_use` error in the Voice screen; text in Chat still works.

### Standalone gateway development page

The gateway's own `static/index.html` (native run or the `compose.standalone.yaml` Docker override) keeps
the older all-in-one Voice/Text tabs, conversation picker, and transcript for gateway-only demos. It does
not include Pi Durable's memory or artifacts views; use the integrated PWA on port 3000 for the real app.

These behaviors are shared by both front-ends:
- **Barge-in:** as soon as VAD confirms speech while TTS is active or the agent is busy, the gateway sends
  `stop_audio` (the browser stops all sources and clears its schedule), discards queued/in-flight TTS, and
  aborts the active Pi Durable run by default. After the utterance is transcribed it is submitted as a
  fresh turn. Any audio for the old run is muted even if it arrives before the abort finishes.
- **Slow tool:** for a voice turn you submitted on the current connection, if the run stays busy with no
  new text for `SLOW_CUE_SECONDS`, the gateway speaks `SLOW_CUE_TEXT` once. If answer text arrives before a
  queued cue starts, the cue is dropped. Cues are not emitted for text turns or replayed runs.
- **Reconnect:** the browser reconnects with backoff and receives a full transcript + active-run sync.
  A run already in progress is displayed (text and status) but is never spoken after reconnect, so
  previously spoken audio is not replayed. Pi Durable runs are not disturbed. The next turn is spoken
  normally.
- Only one live voice connection is allowed per conversation. A second voice tab receives
  `conversation_in_use` and shows the error inline in the Voice screen; text in Chat still works.
  Text in the Pi Durable PWA does not use the voice WebSocket, so typed turns are unaffected.

### Barge-in policies

Set `BARGE_IN_MODE`:

| Value | At speech onset | When the transcript is final |
|---|---|---|
| `interrupt` (default) | Flush audio, cancel TTS, `POST /api/conversations/:id/abort`. | Wait for the abort, then submit as a fresh turn (`whenBusy` omitted). |
| `steer` | Flush audio and cancel TTS; do **not** abort. | Submit with `whenBusy: "steer"` if the run is still active; otherwise submit normally. |

In `steer` mode, Pi Durable may keep the same run. The gateway mutes the generation that was active at
interruption and starts speaking only from the first new generation after the steer is admitted.

Both policies flush audio when only buffered playback remains after the agent run has already ended. Text
submission uses `followUp` when busy and never turns into an abort.

## Memory and the acceptance flow

Memory is an agent responsibility. The Pi Durable agent's `workspace/soul.md` instructs it to curate
`current_state` automatically every turn, and `remember` now upserts by ID so corrections replace a fact
instead of duplicating it. No extra “remember this” phrasing is needed.

Acceptance flow with the real services:

1. Open the gateway UI, create a conversation, select **Voice**.
2. Hold Space and say: “Hi, my name is Dara. I live in Lisbon and I'm allergic to peanuts.” Release.
3. The transcript is submitted to Pi Durable. The agent saves the facts on its own (visible in the
   original PWA's Memory dialog or `GET http://<pi>:3000/api/memory` with the PWA token) and answers; the
   gateway speaks the sanitized answer.
4. In the same conversation, ask by voice or switch to Text and ask: “Where do I live, and what am I
   allergic to?”
5. The agent answers from the profile it saved. A correction such as “I've moved to Porto” updates the
   existing `location` item rather than adding a second location.

Voice turns are affected by the network and model load; the first turn can be slower while weights download.
If a live model ignores automatic memory, inspect the Memory dialog first, then the agent's run in the PWA.
The gateway does not silently add a second extraction pass of its own.

## Models and caching

| | Native macOS (Apple Silicon) | Docker (Linux CPU) |
|---|---|---|
| STT | `mlx-community/parakeet-tdt-0.6b-v3` via `mlx-audio` | `nemo-parakeet-tdt-0.6b-v3` via `onnx-asr` |
| TTS | `mlx-community/Kokoro-82M-bf16` via `mlx-audio` + `misaki[en]` | `kokoro-v1.0.onnx` + `voices-v1.0.bin` via `kokoro-onnx` |
| VAD | Silero v5 `silero_vad.onnx` via ONNX Runtime | same |

The default language is English (`TTS_LANG_CODE=a`, `TTS_ONNX_LANG=en-us`); `TTS_VOICE` selects any Kokoro
voice. Parakeet v3 supports several European languages, but the default Kokoro language path is English.
Use settings/env overrides for other voices/languages; the adapters are deliberately isolated in `stt.py`,
`tts.py`, and `audio_vad.py`.

- Models are **downloaded lazily on first use**, not baked into the image. The Docker image is small, but
  first use needs outbound network access and can take a while (Parakeet ONNX plus Kokoro is roughly 2–3 GB;
  MLX weights are cached under the Hugging Face cache plus `MODEL_CACHE_DIR`).
- Compose stores models in the named volume `voice_gateway_models` at `/models`.
- Silero VAD and Kokoro ONNX model/voices files are downloaded atomically with pinned SHA-256 checksums;
  a tampered cached file is re-downloaded, and a mismatched download fails instead of loading. Hugging Face
  models are pinned to immutable commit revisions (only for the default model repos; custom
  `STT_MODEL`/`TTS_MODEL` overrides are left untouched) and use Hugging Face's own cache. Set `HF_TOKEN` if
  you hit anonymous rate limits.
- STT and TTS each serialize inference through a per-engine lock. Cancellation stops further sentences and
  drops in-flight results, but cannot preempt an ONNX/MLX call already executing; a new turn may wait for
  that call to return. MLX and ONNX engines are single-process, which is appropriate for a personal agent.
- No NVIDIA/CUDA path is provided. CPU ONNX is the Docker target; real-time speed depends on the host.

## Configuration

All settings are environment variables; `.env.example` is the complete annotated list. Audio sample rates
and framing are fixed by the Voice contract (16 kHz / 32 ms input, 24 kHz output), not configuration;
legacy `INPUT_SAMPLE_RATE` / `OUTPUT_SAMPLE_RATE` environment variables are ignored. Important ones:

| Variable | Default | Purpose |
|---|---|---|
| `VOICE_GATEWAY_HOST` / `VOICE_GATEWAY_PORT` | `127.0.0.1` / `8000` | Native/standalone bind address/port. Integrated Compose publishes no gateway host port; the Caddy `web` service on port 3000 proxies `/voice`. `compose.standalone.yaml` maps `${VOICE_GATEWAY_PORT}:8000` on loopback for gateway-only development. |
| `PI_DURABLE_URL` | `http://127.0.0.1:3000` native, `http://agent-blueprint:3000` Compose | Pi Durable HTTP base URL. |
| `PI_DURABLE_SOCKET` | unset | Mounted Unix socket path; when set, the same REST/SSE API is used over UDS instead of TCP. |
| `PWA_AUTH_TOKEN` | falls back to legacy alias `PI_DURABLE_TOKEN` | Canonical session token; set it to Pi Durable's `PWA_AUTH_TOKEN`. Never sent to the browser. `PI_DURABLE_TOKEN` is still accepted as an alias when `PWA_AUTH_TOKEN` is unset, and `PWA_AUTH_TOKEN` wins when both differ. |
| `MOCK_AGENT` / `--mock-agent` | `false` | Use the in-process deterministic agent. CLI flag wins. |
| `MOCK_TOOL_DELAY` | `2.2` | Simulated slow tool delay for mock turns that save facts or ask it to think slowly. |
| `STT_ENGINE`, `TTS_ENGINE` | `auto` | `auto`, `mlx`, `onnx`, or `fake`. `auto` picks MLX on Apple Silicon macOS and ONNX elsewhere. |
| `VAD_ENGINE` | `auto` | `auto`/`onnx` (Silero) or `fake` (energy VAD for development). |
| `STT_MODEL`, `TTS_MODEL` | engine defaults | Override the model repository/name. |
| `TTS_ONNX_MODEL_SHA256`, `TTS_ONNX_VOICES_SHA256` | pinned upstream release checksums | Override the SHA-256 pins for the Kokoro ONNX model and voices files. |
| `STT_REVISION`, `STT_MLX_REVISION`, `TTS_MLX_REVISION` | pinned Hugging Face commits | Override the immutable revisions used for the default ONNX Parakeet, MLX Parakeet, and MLX Kokoro repos. |
| `TTS_VOICE`, `TTS_LANG_CODE`, `TTS_ONNX_LANG`, `TTS_SPEED` | `af_heart`, `a`, `en-us`, `1.0` | Kokoro voice/language/speed. |
| `MODEL_CACHE_DIR` | `~/.cache/voice-gateway`; Compose `/models` | Model cache. |
| `BARGE_IN_MODE` | `interrupt` | `interrupt` or `steer` (see above). |
| `SLOW_CUE_ENABLED`, `SLOW_CUE_SECONDS`, `SLOW_CUE_TEXT` | `true`, `2.0`, `Working on that...` | Slow-tool status cue. |
| `VAD_THRESHOLD`, `VAD_NEGATIVE_THRESHOLD` | `0.5`, `0.35` | Speech onset and continuation thresholds. |
| `VAD_MIN_SPEECH_MS`, `VAD_MIN_SILENCE_MS` | `128`, `550` | Onset confirmation and hands-free end-of-utterance silence (push-to-talk ends on release). |
| `VAD_PRE_ROLL_MS`, `VAD_MAX_SPEECH_S` | `160`, `30` | Audio kept before onset and hard utterance limit. |
| `MAX_CHUNK_CHARS` | `320` | Upper bound for a sanitized TTS chunk. |
| `MAX_SPOKEN_WORDS`, `SPEECH_BUDGET_OFFER_TEXT` | `90`, `Want me to go on?` | Per-turn spoken-answer ceiling backstop (0 disables) and its fallback offer. |

`GET /api/config` exposes only non-sensitive presentation settings. Both `/api/config` and
`/api/health` report the fixed contract `sample_rates` (`{"input": 16000, "output": 24000}`), and
`/api/config` reports `input_frame_ms` (`32`); `GET /api/health` reports the gateway, agent
reachability, and engine load state (it does not load models).

## HTTP and WebSocket surface

In the integrated stack, the browser only uses the first endpoint below through port 3000. The rest are the
gateway's internal/standalone surface, reachable on `agent-net` (or on 8000 with the standalone override).

- `WS /voice?conversation_id=<id>` — bidirectional speech session used by the PWA voice component.
  Omitting the ID creates a conversation.
- `GET /` and `/static/*` — standalone gateway development UI (not exposed through Caddy).
- `GET /api/health`, `GET /healthz`, `GET /api/config`.
- `GET /api/conversations` — proxy to Pi Durable's persisted conversations (or mock list).
- `POST /api/conversations` — create a conversation, returning `{id, title, updatedAt}`.

The full wire contract, with JSON examples, is documented at the top of
[`src/voice_gateway/protocol.py`](src/voice_gateway/protocol.py). In brief:

- Client → gateway: binary PCM16LE mono 16 kHz; `listen_start`/`listen_stop`, `text`,
  `playback_drained`, `ping`.
- Gateway → client: `session`, `sync`, `transcript`, `state`, `vad`, `user_transcript`,
  `assistant_delta`, `assistant_final`, `cue`, `audio_start`/PCM/`audio_end`, `stop_audio`, `bridge`,
  `error`, `pong`.
- Every audio segment is tagged with a monotonically increasing generation. `stop_audio` carries the new
  generation; the server serializes sends so no old-generation binary frame can follow it, and the browser
  independently ignores stale generations.
- A browser reports `playback_drained {generation}` whenever its scheduled queue empties. The gateway uses
  this plus its TTS queue to decide when the agent is truly idle again.

## Project layout

```text
voice-gateway/
├── pyproject.toml / uv.lock       # uv-managed Python project and locked dependencies
├── Dockerfile                     # CPU ONNX runtime image, non-root gateway user
├── compose.yaml                   # standalone/mock only: internal gateway + optional socat UDS profile, external agent-net (integrated prod/dev use the root compose)
├── compose.standalone.yaml        # dev-only override publishing the standalone UI on loopback :8000
├── .env.example
├── src/voice_gateway/
│   ├── config.py                  # env-driven Settings
│   ├── protocol.py                # wire contract, PCM framing/segmenting
│   ├── text_sanitizer.py          # completed-text sanitizer + streaming sentence chunker
│   ├── audio_vad.py               # PCM helpers, Silero ONNX backend, pure VadSegmenter
│   ├── stt.py                     # MLX/ONNX Parakeet + fake engine
│   ├── tts.py                     # MLX/ONNX Kokoro + fake engine
│   ├── pi_bridge.py               # REST/SSE/UDS client and incremental ConversationView reducer
│   ├── mock_agent.py              # deterministic standalone bridge + automatic mock memory
│   ├── speech_ownership.py        # single speech-ownership controller (events in/actions out)
│   ├── spoken_reply.py            # Spoken gist / Written answer parsing, sentence spans, Continuation point, resume playback
│   ├── session.py                 # VoiceSession I/O adapter for controller actions
│   ├── server.py                  # FastAPI app, WebSocket endpoint, CLI
│   └── downloads.py               # atomic cached model downloads
├── static/
│   ├── index.html / styles.css
│   ├── app.js                     # conversation picker, capture, playback, transcript, reconnect
│   └── pcm-worklet.js             # AudioWorklet mono capture
└── tests/
    ├── test_text_sanitizer.py
    ├── test_audio_vad.py
    ├── test_pi_bridge.py
    ├── test_bridge_transport.py   # real HTTP + Unix-socket protocol tests
    ├── test_speech_ownership.py   # controller sequence-replay tests (no asyncio)
    ├── test_session.py            # full session with fake engines
    ├── test_spoken_reply.py       # gist/detail parsing, spans, continuation/resume
    ├── test_voice_contract.py     # pins wire frames/marker against contracts/voice-contract.json
    └── test_server.py             # FastAPI/TestClient WebSocket tests
```

Integrated front-end files live in the parent repo, not in this directory:

```text
../Caddyfile                                      # :3000 -> agent, /voice WS upgrade -> voice-gateway:8000
../docker-compose.yml                             # web (Caddy) + agent + voice-gateway on external agent-net (integrated stack)
../app/src/routes/voice/+page.svelte              # minimal Voice screen (waveform + memory dialog)
../app/src/lib/voice/voice-session.svelte.ts      # capture/playback/WebSocket session for the Voice screen
../app/src/lib/components/VoiceWaveform.svelte    # animation driven by mic/TTS audio levels
../app/static/voice-pcm-worklet.js                # AudioWorklet served by the PWA
```

## Tests and verification

Model-free unit and integration tests (no weights are downloaded):

```bash
cd voice-gateway

# Full suite needs only base + dev dependencies.
uv sync --extra dev
uv run pytest

# Or alongside the native MLX extras:
uv sync --extra mlx --extra dev
uv run pytest

# Syntax-check the browser scripts.
node --check static/app.js
node --check static/pcm-worklet.js
```

The suite covers:

- **Sanitizer/chunker:** code fences → the transcript phrase, inline code, file paths, URLs, raw JSON,
  Markdown; sentence boundaries with abbreviations, decimals and punctuation; incremental delta splitting
  at every byte boundary; bounded chunks; no splitting inside protected spans.
- **VAD:** PCM framing, onset confirmation/pre-roll, short-noise rejection, silence hangover, force-end on
  push-to-talk release, brief-word acceptance, max-length cutoff.
- **Speech ownership controller:** sequence-replay action lists for stop + abort once per onset, no abort
  for tail-only audio, steer only while the run is still active, greeting suppression, cue-once conditions.
- **Session integration (fake engines + mock agent):** voice round trip with binary PCM and streamed
  sentences; text turns never spoken; default abort/replacement flow with no stale audio after
  `stop_audio`; steer flow; reconnect mid-run with zero replayed audio/TTS; slow cue once; typing during
  speech flushes without aborting.
- **Pi Durable bridge:** reducer fixtures for snapshots, partial deltas, final-entry reconciliation,
  generations, non-prefix revisions, and reconnect baselines; real REST + SSE over both TCP and a Unix
  socket against a fake Pi Durable server, including auth failure.
- **FastAPI surface:** health/config/conversation endpoints, UI asset serving, WebSocket voice and text
  loops, in-use conversation rejection, unknown conversation handling, implicit conversation creation.

Agent-side automatic-memory helper tests (from the repository root):

```bash
node --experimental-strip-types --test app/tests/memory-list.test.ts
cd app && npm run check && npm run build
```

Real-engine smoke checks were run on Apple Silicon (MLX Parakeet/Kokoro and ONNX Parakeet/Kokoro) and in
the Docker image with the ONNX CPU stack: a generated spoken introduction was sent through the WebSocket,
transcribed, answered by Pi Durable, sanitized, and returned as streamed 24 kHz audio.

Browser-level checks were run in headless Chromium against the real Compose stack, using a WebAudio
`MediaStreamDestination` as the microphone so the real `AudioWorklet → 16 kHz PCM → WebSocket` path was
exercised. The gateway-only UI check covered the picker, hold-to-talk, voice and text follow-ups, and
hands-free barge-in during a speaking answer. The integrated check ran the actual PWA at
**http://127.0.0.1:3000**: log in → **Voice off** → **Voice on** → hold Space → spoken introduction →
voice turn and reply appear in the existing PWA conversation → Memory badge shows 3 and the Memory dialog
lists name, location, and allergy → Artifacts drawer still opens from the same header. The WS travelled
same-origin through Caddy (`/voice` → `voice-gateway:8000`); no page or console errors were reported.

## Security, privacy, and operations

- The integrated stack is intended for local/personal use: Caddy publishes only host loopback port 3000
  (`127.0.0.1`), while the agent and gateway have no host-published ports. The PWA login protects the app,
  but Caddy proxies `/voice` directly to the gateway; if you expose port 3000 beyond localhost, terminate
  TLS and enforce authentication at that edge proxy (browsers also require a secure context for microphone
  access outside localhost).
- The standalone gateway override binds 8000 to loopback and has no browser login of its own.
- The Pi Durable bearer token is read from `PWA_AUTH_TOKEN` (legacy alias `PI_DURABLE_TOKEN` when unset)
  and used only by the server-side bridge.
- Microphone audio, TTS audio, transcripts in flight, and session state live in memory only. Nothing is
  written to SQLite or disk by the gateway; only model files are cached.
- Gateway restarts drop live WebSockets and current audio. They do not abort Pi Durable runs, delete
  conversations, or alter persisted memory. The browser reconnects with backoff and syncs.
- Barge-in sends Pi Durable's normal abort, which can stop a tool-using run. Side effects already performed
  by the agent cannot be undone.
- `docker compose down` keeps the model cache volume. `docker compose down -v` removes the gateway model
  cache and socket volume, not Pi Durable's data volume.

## Troubleshooting

| Symptom | Check |
|---|---|
| `401` / agent unauthorized | `PWA_AUTH_TOKEN` must equal Pi Durable's `PWA_AUTH_TOKEN` (legacy alias `PI_DURABLE_TOKEN` is still accepted when unset). In the integrated root compose the gateway reads the single root `.env`; only the standalone compose in this directory reads `voice-gateway/.env` — check you're editing the file your stack actually uses. |
| Compose: network `agent-net` not found | The network is external in both compose files; `pnpm deploy`/`scripts/dev.sh` create it if missing, otherwise: `docker network create agent-net`. For a separately managed Pi Durable container, attach it once with `docker network connect`. |
| Compose: host `agent-blueprint` not found | Start Pi Durable from the repository root Compose file, or set `PI_DURABLE_URL=http://<container-name>:3000` for an external container. |
| Voice control says unavailable / `conversation_in_use` | Make sure `voice-gateway` is running in `voice-gateway/`; close any other voice-enabled tab for that conversation, wait for cleanup, then toggle Voice off/on. Text still works while voice is unavailable. |
| Gateway unreachable through port 3000 | Check `docker ps` for `agent-web` (Caddy), `voice-gateway`, and `agent-blueprint`; `docker logs agent-web` shows proxy errors for `/voice`. |
| Microphone error | Allow mic permission; use `http://localhost`/`127.0.0.1` or HTTPS; check the browser console for AudioWorklet errors. |
| Agent interrupts itself while speaking | Use headphones, lower speaker volume, or use push-to-talk; hands-free relies on browser echo cancellation. |
| First turn takes a long time | Weights are still downloading (`docker compose logs -f voice-gateway`). Gateway `/api/health` (via `docker exec agent-web wget -qO- http://voice-gateway:8000/api/health`) shows `engines.*.loaded`. |
| No speech detected | Check `VAD_THRESHOLD`; speak after the listening state appears and hold the key while speaking. |
| Cue never plays in mock mode | Mock turns only delay when they save facts or contain “slow/take your time/think hard”; check `MOCK_TOOL_DELAY` and `SLOW_CUE_*`. |
| Voice answer is cut off after a reconnect | By design: a run already in progress at reconnect is synced as text/status and never replayed as audio. Ask again or continue in a new turn. |
| Browser has no sound | Click/press once to unlock WebAudio; verify the output volume and that `audio_start`/PCM frames arrive in DevTools. |
