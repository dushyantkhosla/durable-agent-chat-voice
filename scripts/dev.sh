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

export WORKSPACE_DIR="$ROOT/workspace"
export DATA_DIR="$ROOT/app/.dev-data"
mkdir -p "$DATA_DIR"

export VOICE_GATEWAY_DEV_PORT="${VOICE_GATEWAY_DEV_PORT:-8001}"

# Start only the dev gateway from the root compose project + dev override.
# No --build: the dev override bind-mounts gateway src/static (hot reload), so
# the image only supplies dependencies — compose builds it automatically when
# missing. Rebuild manually (`docker compose build voice-gateway`) after
# changing voice-gateway/pyproject.toml, uv.lock, or the Dockerfile.
# Prod agent/web services are not touched.
# (rm first: clears any pre-compose manually-run voice-gateway-dev container.)
docker rm -f voice-gateway-dev >/dev/null 2>&1 || true
docker compose -f docker-compose.yml -f compose.dev.yaml up -d voice-gateway

echo "Dev voice gateway: ws://127.0.0.1:${VOICE_GATEWAY_DEV_PORT} -> http://host.docker.internal:${APP_PORT}"
echo "Dev PWA + agent:   http://localhost:${APP_PORT}  (data: app/.dev-data)"
cd "$ROOT/app"
VOICE_GATEWAY_DEV_URL="http://127.0.0.1:${VOICE_GATEWAY_DEV_PORT}" \
  exec npm run dev -- --host 127.0.0.1 --port "$APP_PORT" --strictPort
