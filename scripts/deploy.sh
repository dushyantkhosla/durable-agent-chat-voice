#!/usr/bin/env bash
# Production deploy: first-run setup (cp .env.example .env + prompts when .env
# is missing), then build and start the full root compose stack
# (web + agent + voice-gateway) detached. Config comes from the root .env.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "== agent-blueprint deploy =="

section() {
  printf '\n== %s ==\n' "$1"
}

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
  # prompt_default VAR "Label" "default" — brackets only shown for non-empty defaults.
  local var="$1" label="$2" default="$3" answer
  if [ -n "$default" ]; then
    read -r -p "${label} [${default}]: " answer
  else
    read -r -p "${label}: " answer
  fi
  if [ -z "$answer" ]; then answer="$default"; fi
  printf -v "$var" '%s' "$answer"
}

prompt_tts_voice() {
  # prompt_tts_voice — ask voice gender, then which voice; sets
  # TTS_VOICE_VALUE / TTS_ONNX_LANG_VALUE / TTS_LANG_CODE_VALUE. Offers the
  # English Kokoro voices (the gateway's supported default language path),
  # American first then British; the matching language codes are derived
  # from the chosen voice's prefix. Voices are listed by friendly name
  # grouped under their accent (e.g. "Heart" under American English, for
  # af_heart internally). Enter accepts the first (default) voice; a number
  # or a displayed name both work, anything else keeps the default.
  local gender_choice choice choice_lc i voice group suffix label default_suffix default_label
  local -a options=()
  echo "Voice gender:"
  echo "  1) Female"
  echo "  2) Male"
  read -r -p "Voice gender [1]: " gender_choice
  case "${gender_choice:-1}" in
    2|m|M|male|Male|MALE) options=(am_michael am_adam am_echo am_eric am_fenrir am_liam am_onyx am_puck am_santa bm_daniel bm_fable bm_george bm_lewis) ;;
    *)                     options=(af_heart af_alloy af_aoede af_bella af_jessica af_kore af_nicole af_nova af_river af_sarah af_sky bf_alice bf_emma bf_isabella bf_lily) ;;
  esac
  echo "Voices:"
  i=1
  group=""
  for voice in "${options[@]}"; do
    case "$voice" in
      bf_*|bm_*)
        if [ "$group" != British ]; then echo " British English:"; group="British"; fi
        ;;
      *)
        if [ "$group" != American ]; then echo " American English:"; group="American"; fi
        ;;
    esac
    suffix="${voice#*_}"
    label="$(printf '%s' "${suffix:0:1}" | tr '[:lower:]' '[:upper:]')${suffix:1}"
    printf '  %2d) %s\n' "$i" "$label"
    i=$((i + 1))
  done
  default_suffix="${options[0]#*_}"
  default_label="$(printf '%s' "${default_suffix:0:1}" | tr '[:lower:]' '[:upper:]')${default_suffix:1}"
  read -r -p "Voice number or name [${default_label}]: " choice
  TTS_VOICE_VALUE="${options[0]}"
  case "${choice:-}" in
    "") ;;
    *[!0-9]*)
      choice_lc=$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')
      for voice in "${options[@]}"; do
        suffix="${voice#*_}"
        if [ "$voice" = "$choice_lc" ] || [ "$suffix" = "$choice_lc" ]; then TTS_VOICE_VALUE="$voice"; fi
      done
      ;;
    *)
      if [ "$choice" -ge 1 ] && [ "$choice" -le "${#options[@]}" ]; then
        TTS_VOICE_VALUE="${options[$((10#$choice - 1))]}"
      fi
      ;;
  esac
  case "$TTS_VOICE_VALUE" in
    bf_*|bm_*) TTS_ONNX_LANG_VALUE="en-gb"; TTS_LANG_CODE_VALUE="b" ;;
    *)         TTS_ONNX_LANG_VALUE="en-us"; TTS_LANG_CODE_VALUE="a" ;;
  esac
}

agent_container_prefix() {
  # agent_container_prefix NAME -> Docker-safe slug (lowercase, [a-z0-9-]).
  local slug
  slug=$(printf '%s' "${1:-Assistant}" \
    | tr '[:upper:]' '[:lower:]' \
    | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//')
  slug=$(printf '%s' "$slug" | cut -c1-40 | sed -E 's/-+$//')
  if [ -z "$slug" ]; then slug="assistant"; fi
  printf '%s' "$slug"
}

provider_key_var() {
  # provider_key_var PROVIDER -> env var holding that provider's API key (or empty).
  case "$1" in
    openai) echo OPENAI_API_KEY ;;
    anthropic) echo ANTHROPIC_API_KEY ;;
    opencode-go) echo OPENCODE_API_KEY ;;
    openrouter) echo OPENROUTER_API_KEY ;;
    deepseek) echo DEEPSEEK_API_KEY ;;
    *) echo "" ;;
  esac
}

port_in_use() {
  # lsof (macOS) preferred; ss (Linux) fallback — minimal servers may lack lsof,
  # which previously made this check silently pass while Docker failed to bind.
  if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; then
    return 0
  fi
  if command -v ss >/dev/null 2>&1 && ss -tln 2>/dev/null | grep -Eq ":$1[[:space:]]"; then
    return 0
  fi
  return 1
}

next_free_port() {
  # First port not in use — except a port held only by our own previous
  # web container (legacy agent-web or the current <prefix>-web) counts as
  # reusable (redeploy after rm .env would otherwise drift upward past our
  # own still-running web container).
  local p="$1" owners foreign
  while port_in_use "$p"; do
    owners=$(docker ps --format '{{.Names}}' --filter "publish=${p}" 2>/dev/null)
    foreign=$(printf '%s\n' "$owners" | grep -vx -e 'agent-web' -e "${WEB_CONTAINER_NAME:-assistant-web}" || true)
    if [ -n "$owners" ] && [ -z "$foreign" ]; then break; fi
    p=$((p + 1))
  done
  echo "$p"
}

offer_next_free_port() {
  # offer_next_free_port CURRENT_PORT — if interactive, offer the next free
  # port; on accept, update PORT (and any :PORT in PUBLIC_URL) in .env and
  # set DEPLOY_PORT. Returns 0 accepted, 1 declined / non-interactive.
  local current="$1" suggested answer new_url
  [ -t 0 ] || return 1
  suggested=$(next_free_port "$current")
  printf '\n== Port ==\n'
  echo "Port ${current} is already in use on this host (next free: ${suggested})."
  read -r -p "Use port ${suggested} instead? [Y/n]: " answer
  case "$answer" in
    n|N|no|NO) echo "Keeping port ${current}."; return 1 ;;
  esac
  set_env PORT "$suggested"
  DEPLOY_PORT="$suggested"
  local current_url
  current_url=$(grep -E '^PUBLIC_URL=' .env | tail -1 | cut -d= -f2- || true)
  if [ -n "$current_url" ]; then
    # Ports are plain integers, safe to interpolate into the sed pattern.
    new_url=$(printf '%s' "$current_url" | sed -E "s/:${current}([/:]|$)/:${suggested}\\1/")
    if [ "$new_url" != "$current_url" ]; then
      set_env PUBLIC_URL "$new_url"
      echo "Updated PUBLIC_URL port in .env to match."
    fi
  fi
  echo "Updated .env: PORT=${suggested}"
  return 0
}

approve_env_key() {
  # approve_env_key KEY_VAR — tell the user the key was found in their
  # environment and ask before using it directly via compose interpolation.
  # Returns 0 = approved, 1 = declined. Non-interactive: notice + approve.
  local key_var="$1" answer
  echo "${key_var} detected in your environment."
  if [ -t 0 ]; then
    read -r -p "Use it directly from the environment (not written to .env)? [Y/n]: " answer
    case "$answer" in
      n|N|no|NO) return 1 ;;
      *) return 0 ;;
    esac
  else
    echo "(non-interactive session: using it directly)"
    return 0
  fi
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
    section "First-run setup (Enter accepts the default in [brackets])"

    prompt_secret PWA_TOKEN "PWA_AUTH_TOKEN (blank = generate a random token)"
    if [ -z "$PWA_TOKEN" ]; then
      PWA_TOKEN=$(openssl rand -hex 24)
      echo "Generated a random PWA_AUTH_TOKEN (stored in .env)."
    fi
    set_env PWA_AUTH_TOKEN "$PWA_TOKEN"

    section "Model provider"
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
    section "Provider API key"
    # Provider key: if set in the host environment, tell the user and ask
    # before using it directly (compose interpolation; nothing written to
    # .env). Declining falls back to paste-to-store in .env. If not set in
    # the environment, offer paste-to-store directly.
    DECLINED_ENV_KEY=""
    APPROVED_ENV_KEY=""
    if [ -n "${!KEY_VAR:-}" ]; then
      if approve_env_key "$KEY_VAR"; then
        APPROVED_ENV_KEY="$KEY_VAR"
        echo "Using ${KEY_VAR} from your environment."
      else
        prompt_secret API_KEY "Paste ${KEY_VAR} to store in .env instead, or press Enter to skip"
        if [ -n "$API_KEY" ]; then
          set_env "$KEY_VAR" "$API_KEY"
          DECLINED_ENV_KEY="$KEY_VAR"
        else
          echo "Skipped — preflight below will ask again / remind you."
        fi
      fi
    else
      prompt_secret API_KEY "${KEY_VAR} is not set in your environment. Paste it to store in .env, or press Enter to skip"
      if [ -n "$API_KEY" ]; then
        set_env "$KEY_VAR" "$API_KEY"
      else
        echo "Skipped — export ${KEY_VAR}=... in your shell before deploying (preflight below will remind you)."
      fi
    fi

    section "Web search"
    echo "Powers the agent's web_search tool (skip with none; add the key to .env later):"
    echo "  1) exa       (free ~2,500 searches/month, no card)"
    echo "  2) brave     (free ~1,000 searches/month via monthly credit)"
    echo "  3) none"
    read -r -p "Search provider number [1]: " choice
    case "${choice:-1}" in
      2|brave) SEARCH_PROVIDER_VALUE=brave; SEARCH_KEY_VAR=BRAVE_API_KEY; SEARCH_KEY_LABEL="BRAVE_API_KEY" ;;
      3|none) SEARCH_PROVIDER_VALUE=none; SEARCH_KEY_VAR=""; SEARCH_KEY_LABEL="" ;;
      *) SEARCH_PROVIDER_VALUE=exa; SEARCH_KEY_VAR=EXA_API_KEY; SEARCH_KEY_LABEL="EXA_API_KEY" ;;
    esac
    set_env SEARCH_PROVIDER "$SEARCH_PROVIDER_VALUE"
    if [ -n "$SEARCH_KEY_VAR" ]; then
      prompt_secret SEARCH_KEY_VALUE "${SEARCH_KEY_LABEL} (blank = skip for now)"
      set_env "$SEARCH_KEY_VAR" "$SEARCH_KEY_VALUE"
    fi

    section "Agent"
    prompt_default AGENT_NAME_VALUE "AGENT_NAME" "Assistant"
    set_env AGENT_NAME "$AGENT_NAME_VALUE"
    AGENT_CONTAINER_PREFIX=$(agent_container_prefix "$AGENT_NAME_VALUE")
    export AGENT_CONTAINER_PREFIX
    WEB_CONTAINER_NAME="${AGENT_CONTAINER_PREFIX}-web"
    set_env AGENT_CONTAINER_PREFIX "$AGENT_CONTAINER_PREFIX"

    section "Voice"
    prompt_tts_voice
    set_env TTS_VOICE "$TTS_VOICE_VALUE"
    set_env TTS_ONNX_LANG "$TTS_ONNX_LANG_VALUE"
    set_env TTS_LANG_CODE "$TTS_LANG_CODE_VALUE"

    section "Network"
    echo "Bind address:"
    echo "  A) 127.0.0.1 — this host only (default)"
    echo "  B) 0.0.0.0 — reachable on the LAN"
    read -r -p "Bind address [A]: " bind_choice
    case "${bind_choice:-A}" in
      B|b|2|0.0.0.0) HOST_BIND_VALUE="0.0.0.0" ;;
      *)             HOST_BIND_VALUE="127.0.0.1" ;;
    esac
    set_env HOST_BIND "$HOST_BIND_VALUE"

    section "Port"
    prompt_default PORT_VALUE "PORT" "3000"
    if port_in_use "$PORT_VALUE"; then
      SUGGESTED_PORT=$(next_free_port "$PORT_VALUE")
      echo "Port ${PORT_VALUE} is already in use on this host."
      read -r -p "Use port ${SUGGESTED_PORT} instead? [Y/n]: " port_answer
      case "$port_answer" in
        n|N|no|NO) echo "Keeping ${PORT_VALUE} (compose will fail to bind if it stays occupied)." ;;
        *) PORT_VALUE="$SUGGESTED_PORT"; echo "Using port ${PORT_VALUE}." ;;
      esac
    fi
    set_env PORT "$PORT_VALUE"

    prompt_default PUBLIC_URL_VALUE "PUBLIC_URL (your https:// subdomain, blank = auto localhost)" ""
    if [ -n "$PUBLIC_URL_VALUE" ]; then
      set_env PUBLIC_URL "$PUBLIC_URL_VALUE"
    fi

    prompt_default HTTPS_VALUE "Serving over HTTPS (sets COOKIE_SECURE)" "y/N"
    case "$HTTPS_VALUE" in
      y|Y|yes|YES) set_env COOKIE_SECURE "true" ;;
      *)           set_env COOKIE_SECURE "false" ;;
    esac

    echo
    echo "Wrote .env (provider=${PROVIDER}, model=${MODEL_ID}, search=${SEARCH_PROVIDER_VALUE}, voice=${TTS_VOICE_VALUE}, bind=${HOST_BIND_VALUE}:${PORT_VALUE}, containers=${AGENT_CONTAINER_PREFIX}-*)."
    echo "Re-run with the .env edited by hand any time; AGENT_CONTAINER_PREFIX is refreshed from AGENT_NAME on every deploy."
  else
    echo "No tty for interactive setup: edit .env (set PWA_AUTH_TOKEN + provider key/model), then re-run." >&2
    exit 1
  fi
fi

# --- Container-name prefix (every run) ---------------------------------------
# Derive AGENT_CONTAINER_PREFIX from the current AGENT_NAME so containers are
# grouped as <prefix>, <prefix>-web, <prefix>-voice-gateway, etc. This also
# migrates existing .env files that predate the variable, and tracks manual
# AGENT_NAME edits on the next deploy.
DEPLOY_AGENT_NAME=$(grep -E '^AGENT_NAME=' .env | tail -1 | cut -d= -f2- || true)
AGENT_CONTAINER_PREFIX=$(agent_container_prefix "${DEPLOY_AGENT_NAME:-Assistant}")
export AGENT_CONTAINER_PREFIX
WEB_CONTAINER_NAME="${AGENT_CONTAINER_PREFIX}-web"
set_env AGENT_CONTAINER_PREFIX "$AGENT_CONTAINER_PREFIX"

# --- Provider-key preflight (every run) ------------------------------------
# OK if the key is in the host environment (compose reads it directly) or in
# .env. Otherwise fail here with instructions instead of deploying broken.
PREFLIGHT_PROVIDER=$(grep -E '^MODEL_PROVIDER=' .env | tail -1 | cut -d= -f2- || true)
PREFLIGHT_KEY_VAR=$(provider_key_var "$PREFLIGHT_PROVIDER")
if [ -n "$PREFLIGHT_KEY_VAR" ]; then
  if [ -n "${!PREFLIGHT_KEY_VAR:-}" ] && [ "${DECLINED_ENV_KEY:-}" != "$PREFLIGHT_KEY_VAR" ]; then
    if [ "${APPROVED_ENV_KEY:-}" = "$PREFLIGHT_KEY_VAR" ]; then
      : # already announced + approved during setup this run; stay quiet
    elif section "Provider API key" && approve_env_key "$PREFLIGHT_KEY_VAR"; then
      echo "Using ${PREFLIGHT_KEY_VAR} from your environment."
    elif grep -Eq "^${PREFLIGHT_KEY_VAR}=.+" .env; then
      DECLINED_ENV_KEY="$PREFLIGHT_KEY_VAR"
      echo "Environment use declined — using ${PREFLIGHT_KEY_VAR} from .env instead."
    else
      echo "${PREFLIGHT_KEY_VAR} environment use declined and no value stored in .env." >&2
      echo "Fix either way, then re-run deploy:" >&2
      echo "  export ${PREFLIGHT_KEY_VAR}=<your key>   # read by compose directly (with your approval), nothing stored" >&2
      echo "  # or add ${PREFLIGHT_KEY_VAR}=<your key> to .env" >&2
      exit 1
    fi
  elif grep -Eq "^${PREFLIGHT_KEY_VAR}=.+" .env; then
    if [ "${DECLINED_ENV_KEY:-}" = "$PREFLIGHT_KEY_VAR" ]; then
      echo "${PREFLIGHT_KEY_VAR} found in .env (environment value declined, will be unset for compose)."
    else
      echo "${PREFLIGHT_KEY_VAR} found in .env."
    fi
  else
    echo "${PREFLIGHT_KEY_VAR} not found in your environment or .env." >&2
    echo "Fix either way, then re-run deploy:" >&2
    echo "  export ${PREFLIGHT_KEY_VAR}=<your key>   # read by compose directly (with your approval), nothing stored" >&2
    echo "  # or add ${PREFLIGHT_KEY_VAR}=<your key> to .env" >&2
    exit 1
  fi
fi
# Declined environment key: unset it so compose interpolation falls through
# to the .env value instead of silently preferring the environment.
if [ -n "${DECLINED_ENV_KEY:-}" ]; then
  unset "$DECLINED_ENV_KEY"
fi

# --- Port preflight (every run) ---------------------------------------------
# Abort early (with a clear message) if the configured host port is held by a
# process other than our own web container, instead of a raw docker bind error.
DEPLOY_PORT=$(grep -E '^PORT=' .env | tail -1 | cut -d= -f2- || true)
DEPLOY_PORT="${DEPLOY_PORT:-3000}"
if port_in_use "$DEPLOY_PORT"; then
  # Our own web container holding the port is fine (redeploy, including a
  # legacy agent-web from before dynamic naming); any other holder will
  # collide at bind time. Offer the next free port (updating .env) —
  # the same flow as first-run setup — instead of failing outright.
  PORT_OWNERS=$(docker ps --format '{{.Names}}' --filter "publish=${DEPLOY_PORT}" 2>/dev/null)
  FOREIGN_OWNERS=$(printf '%s\n' "$PORT_OWNERS" | grep -vx -e 'agent-web' -e "$WEB_CONTAINER_NAME" | head -3 || true)
  PORT_CONFLICT=0
  if [ -n "$FOREIGN_OWNERS" ]; then
    echo "Host port ${DEPLOY_PORT} is already published by: $(printf '%s' "$FOREIGN_OWNERS" | paste -sd ', ' -)"
    PORT_CONFLICT=1
  elif ! printf '%s\n' "$PORT_OWNERS" | grep -qx -e 'agent-web' -e "$WEB_CONTAINER_NAME"; then
    echo "Host port ${DEPLOY_PORT} is already in use by another process on this host."
    PORT_CONFLICT=1
  fi
  if [ "$PORT_CONFLICT" = 1 ] && ! offer_next_free_port "$DEPLOY_PORT"; then
    echo "Port ${DEPLOY_PORT} remains occupied. Free it, or set PORT=<free port> in .env and re-run deploy." >&2
    exit 1
  fi
fi

# --- Caddy hint --------------------------------------------------------------
# When PUBLIC_URL names a host, print the exact entry for the user's own
# (outer) Caddy so the subdomain proxies to this stack's published port.
PUBLIC_URL_VAL=$(grep -E '^PUBLIC_URL=' .env | tail -1 | cut -d= -f2- || true)
case "$PUBLIC_URL_VAL" in
  http://*|https://*)
    PUBLIC_HOST=$(printf '%s' "$PUBLIC_URL_VAL" | sed -E 's#^[a-zA-Z][a-zA-Z0-9+.-]*://([^/:]+).*#\1#')
    if [ -n "$PUBLIC_HOST" ] && [ "$PUBLIC_HOST" != "$PUBLIC_URL_VAL" ]; then
      section "Caddy reverse proxy"
      echo "Add this entry to your Caddyfile (adjust the upstream host if Caddy"
      echo "runs on another machine/container — use this server's LAN IP instead"
      echo "of 127.0.0.1):"
      echo "----------------------------------------"
      echo "${PUBLIC_HOST} {"
      echo "    reverse_proxy 127.0.0.1:${DEPLOY_PORT:-3000}"
      echo "}"
      echo "----------------------------------------"
      echo "Point DNS for ${PUBLIC_HOST} at this server and open 80/443 for automatic HTTPS."
    fi
    ;;
esac

# External network/volumes (see docker-compose.yml): create if missing.
docker network create agent-net >/dev/null 2>&1 || true
docker volume create voice-gateway_voice_gateway_models >/dev/null
docker volume create voice-gateway_pi_durable_socket >/dev/null

section "Build"
echo "(quiet — rerun 'docker compose build' for full logs)"
docker compose build --quiet

section "Start"
docker compose --progress=quiet up -d

section "Status"
docker compose ps --format '{{.Name}}\t{{.Status}}' 2>/dev/null | \
  while IFS="$(printf '\t')" read -r svc_name svc_status; do
    [ -n "$svc_name" ] && printf '  %-18s %s\n' "$svc_name" "$svc_status"
  done

section "Done"
if [ -n "${PUBLIC_URL_VAL:-}" ]; then
  echo "Open ${PUBLIC_URL_VAL}"
else
  echo "Open http://localhost:${DEPLOY_PORT:-3000}"
fi
echo "Logs: docker compose logs -f agent voice-gateway"
