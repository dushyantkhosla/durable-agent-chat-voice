#!/usr/bin/env bash
# Production deploy: build and start the full root compose stack
# (web + agent + voice-gateway) detached. Config comes from the root .env.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ ! -f .env ]; then
  echo "Missing .env — run: cp .env.example .env  (then set PWA_AUTH_TOKEN + provider key/model)" >&2
  exit 1
fi

# External network/volumes (see docker-compose.yml): create if missing.
docker network create agent-net >/dev/null 2>&1 || true
docker volume create voice-gateway_voice_gateway_models >/dev/null
docker volume create voice-gateway_pi_durable_socket >/dev/null

docker compose up -d --build
docker compose ps
