#!/usr/bin/env bash
# Local hot-reload dev server for the PWA + a dedicated dev voice gateway.
# Source changes in app/src and workspace/soul.md apply without rebuilding
# images; gateway Python changes hot-reload via the bind-mounted src in
# compose.dev.yaml (uvicorn --reload). The dev gateway reaches this host dev
# server through host.docker.internal and is exposed only on loopback.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

set -a
# shellcheck disable=SC1091
source "$ROOT/.env"
set +a

# Pick the first free port starting at DEV_PORT (default 5173) so other
# projects on 5173 do not collide.
APP_PORT="${DEV_PORT:-5173}"
port_in_use() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}
while port_in_use "$APP_PORT"; do
  APP_PORT=$((APP_PORT + 1))
done
export APP_PORT
# Root .env sets PORT=3000 (prod); the harness log/URLs should name the dev port.
export PUBLIC_URL="http://localhost:${APP_PORT}"

export WORKSPACE_DIR="$ROOT/workspace"
export DATA_DIR="$ROOT/app/.dev-data"
mkdir -p "$DATA_DIR"

export VOICE_GATEWAY_DEV_PORT="${VOICE_GATEWAY_DEV_PORT:-8001}"

# Start only the dev gateway from the root compose project + dev override.
# The image only supplies dependencies (src/static are bind-mounted with
# hot reload), so rebuild only when the dependency inputs change: hash
# Dockerfile + pyproject.toml + uv.lock and compare with the stamp written
# after the last successful build/start. Missing image also builds (compose
# would auto-build anyway, but the explicit flag keeps the stamp honest).
# Prod agent/web services are not touched.
# (rm first: clears any pre-compose manually-run voice-gateway-dev container.)
docker rm -f voice-gateway-dev >/dev/null 2>&1 || true
# External network/volumes (see docker-compose.yml): create if missing.
docker network create agent-net >/dev/null 2>&1 || true
docker volume create voice-gateway_voice_gateway_models >/dev/null
docker volume create voice-gateway_pi_durable_socket >/dev/null
sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum; else shasum -a 256; fi
}
DEPS_HASH="$(cat voice-gateway/Dockerfile voice-gateway/pyproject.toml voice-gateway/uv.lock | sha256 | awk '{print $1}')"
STAMP_FILE="$DATA_DIR/.voice-gateway-image.hash"
BUILD_FLAG=""
if ! docker image inspect voice-gateway:local >/dev/null 2>&1 \
  || [ ! -f "$STAMP_FILE" ] \
  || [ "$(cat "$STAMP_FILE")" != "$DEPS_HASH" ]; then
  BUILD_FLAG="--build"
fi
# shellcheck disable=SC2086 # BUILD_FLAG is either empty or "--build"
docker compose -f docker-compose.yml -f compose.dev.yaml up -d $BUILD_FLAG voice-gateway
printf '%s' "$DEPS_HASH" > "$STAMP_FILE"

echo "Dev voice gateway: ws://127.0.0.1:${VOICE_GATEWAY_DEV_PORT} -> http://host.docker.internal:${APP_PORT}"
echo "Dev PWA + agent:   http://localhost:${APP_PORT}  (data: app/.dev-data)"
cd "$ROOT/app"
VOICE_GATEWAY_DEV_URL="http://127.0.0.1:${VOICE_GATEWAY_DEV_PORT}" \
  exec npm run dev -- --host 127.0.0.1 --port "$APP_PORT" --strictPort
