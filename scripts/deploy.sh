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

docker compose up -d --build
docker compose ps
