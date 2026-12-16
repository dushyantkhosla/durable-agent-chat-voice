#!/usr/bin/env bash
# Local hot-reload dev server for the PWA + a dedicated dev voice gateway.
# Source changes in app/src and workspace/soul.md apply without rebuilding
# the Docker images. The dev gateway reaches this host dev server through
# host.docker.internal and is exposed only on loopback.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

set -a
# shellcheck disable=SC1091
source "$ROOT/.env"
set +a

# Pick the first free port starting at DEV_PORT (default 5173) so other
# projects on 5173 do not collide.
PORT="${DEV_PORT:-5173}"
port_in_use() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}
while port_in_use "$PORT"; do
  PORT=$((PORT + 1))
done

export WORKSPACE_DIR="$ROOT/workspace"
export DATA_DIR="$ROOT/app/.dev-data"
mkdir -p "$DATA_DIR"

GATEWAY_PORT="${VOICE_GATEWAY_DEV_PORT:-8001}"

docker rm -f voice-gateway-dev >/dev/null 2>&1 || true
docker run -d --name voice-gateway-dev --restart unless-stopped \
  --network agent-net \
  -p "127.0.0.1:${GATEWAY_PORT}:8000" \
  --env-file "$ROOT/voice-gateway/.env" \
  -e "PI_DURABLE_URL=http://host.docker.internal:${PORT}" \
  -e VOICE_GATEWAY_HOST=0.0.0.0 \
  -e VOICE_GATEWAY_PORT=8000 \
  -e MODEL_CACHE_DIR=/models \
  -e HF_HOME=/models/huggingface \
  -e STT_ENGINE=onnx \
  -e TTS_ENGINE=onnx \
  -e VAD_ENGINE=onnx \
  -e MOCK_AGENT=false \
  -v voice-gateway_voice_gateway_models:/models \
  voice-gateway:local >/dev/null

echo "Dev voice gateway: ws://127.0.0.1:${GATEWAY_PORT} -> http://host.docker.internal:${PORT}"
echo "Dev PWA + agent:   http://localhost:${PORT}  (data: app/.dev-data)"
cd "$ROOT/app"
VOICE_GATEWAY_DEV_URL="http://127.0.0.1:${GATEWAY_PORT}" \
  exec npm run dev -- --host 127.0.0.1 --port "$PORT" --strictPort
