#!/usr/bin/env bash
# Production deploy: first-run setup (cp .env.example .env + prompts when .env
# is missing), then build and start the full root compose stack
# (web + agent + voice-gateway) detached. Config comes from the root .env.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# --- .env: create + interactive setup on first run only -------------------
set_env() {
  # set_env KEY VALUE — replace the active KEY= line if present, else the
  # first commented-out KEY= line (e.g. HOST_BIND in .env.example), else append.
  # Value travels via the environment so no escaping is needed anywhere.
  # Active lines win over commented examples (# MODEL_PROVIDER=openai above
  # the real line in .env.example must not be replaced first).
  local key="$1" value="$2" pattern
  if grep -Eq "^${key}=" .env; then
    pattern="^${key}="
  elif grep -Eq "^#[[:space:]]*${key}=" .env; then
    pattern="^#?[[:space:]]*${key}="
  else
    printf '%s=%s\n' "$key" "$value" >> .env
    return
  fi
  VAL="$value" PAT="$pattern" awk -v k="$key" '
    BEGIN { v = ENVIRON["VAL"]; pat = ENVIRON["PAT"]; done = 0 }
    !done && $0 ~ pat { print k "=" v; done = 1; next }
    { print }
  ' .env > .env.tmp && mv .env.tmp .env
}

prompt_default() {
  # prompt_default VAR "Label" "default"
  local var="$1" label="$2" default="$3" answer
  read -r -p "${label} [${default}]: " answer
  if [ -z "$answer" ]; then answer="$default"; fi
  printf -v "$var" '%s' "$answer"
}

prompt_secret() {
  # prompt_secret VAR "Label" — hidden input, no echo.
  local var="$1" label="$2" answer
  read -r -s -p "${label}: " answer
  echo
  printf -v "$var" '%s' "$answer"
}

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example."
  if [ -t 0 ]; then
    echo
    echo "--- First-run setup (Enter accepts the default in [brackets]) ---"

    prompt_secret PWA_TOKEN "PWA_AUTH_TOKEN (blank = generate a random token)"
    if [ -z "$PWA_TOKEN" ]; then
      PWA_TOKEN=$(openssl rand -hex 24)
      echo "Generated a random PWA_AUTH_TOKEN (stored in .env)."
    fi
    set_env PWA_AUTH_TOKEN "$PWA_TOKEN"

    echo
    echo "Model provider:"
    echo "  1) openai       2) anthropic    3) opencode-go"
    echo "  4) openrouter   5) deepseek"
    read -r -p "Provider number [3]: " choice
    case "${choice:-3}" in
      1) PROVIDER=openai;       DEFAULT_MODEL=gpt-4o-mini;                  KEY_VAR=OPENAI_API_KEY ;;
      2) PROVIDER=anthropic;    DEFAULT_MODEL=claude-sonnet-4-5;            KEY_VAR=ANTHROPIC_API_KEY ;;
      4) PROVIDER=openrouter;   DEFAULT_MODEL=anthropic/claude-sonnet-4.5;  KEY_VAR=OPENROUTER_API_KEY ;;
      5) PROVIDER=deepseek;     DEFAULT_MODEL=deepseek-chat;                KEY_VAR=DEEPSEEK_API_KEY ;;
      *) PROVIDER=opencode-go;  DEFAULT_MODEL=deepseek-v4.1-flash;          KEY_VAR=OPENCODE_API_KEY ;;
    esac
    set_env MODEL_PROVIDER "$PROVIDER"
    prompt_default MODEL_ID "MODEL_ID" "$DEFAULT_MODEL"
    set_env MODEL_ID "$MODEL_ID"
    prompt_secret API_KEY "${KEY_VAR} for ${PROVIDER}"
    if [ -n "$API_KEY" ]; then set_env "$KEY_VAR" "$API_KEY"; fi

    prompt_default AGENT_NAME_VALUE "AGENT_NAME" "Assistant"
    set_env AGENT_NAME "$AGENT_NAME_VALUE"

    echo
    echo "Bind address: 127.0.0.1 = this host only; 0.0.0.0 = reachable on the LAN."
    prompt_default HOST_BIND_VALUE "HOST_BIND" "127.0.0.1"
    set_env HOST_BIND "$HOST_BIND_VALUE"

    prompt_default PORT_VALUE "PORT" "3000"
    set_env PORT "$PORT_VALUE"

    prompt_default PUBLIC_URL_VALUE "PUBLIC_URL (your https:// subdomain, blank = auto localhost)" ""
    if [ -n "$PUBLIC_URL_VALUE" ]; then
      set_env PUBLIC_URL "$PUBLIC_URL_VALUE"
    fi

    prompt_default HTTPS_VALUE "Serving over HTTPS (sets COOKIE_SECURE) [y/N]" ""
    case "$HTTPS_VALUE" in
      y|Y|yes|YES) set_env COOKIE_SECURE "true" ;;
      *)           set_env COOKIE_SECURE "false" ;;
    esac

    echo
    echo "Wrote .env (provider=${PROVIDER}, model=${MODEL_ID}, bind=${HOST_BIND_VALUE}:${PORT_VALUE})."
    echo "Re-run with the .env edited by hand any time; deploy never overwrites an existing .env."
  else
    echo "No tty for interactive setup: edit .env (set PWA_AUTH_TOKEN + provider key/model), then re-run." >&2
    exit 1
  fi
fi

# External network/volumes (see docker-compose.yml): create if missing.
docker network create agent-net >/dev/null 2>&1 || true
docker volume create voice-gateway_voice_gateway_models >/dev/null
docker volume create voice-gateway_pi_durable_socket >/dev/null

docker compose up -d --build
docker compose ps
