# syntax=docker/dockerfile:1

# CPU-only Linux runtime. Native Apple Silicon runs use the optional `mlx`
# extra instead (see README); this image installs `onnx` for Parakeet + Kokoro.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.23 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    MODEL_CACHE_DIR=/models \
    HF_HOME=/models/huggingface \
    VOICE_GATEWAY_HOST=0.0.0.0 \
    VOICE_GATEWAY_PORT=8000

# espeak-ng supplies phonemization data used by Kokoro ONNX; curl is for the
# container healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl espeak-ng \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin gateway \
    && mkdir -p /app /models /opt/venv \
    && chown -R gateway:gateway /app /models /opt/venv

WORKDIR /app
COPY --chown=gateway:gateway pyproject.toml uv.lock README.md ./

# Install third-party dependencies first for layer caching. The project itself
# is installed after source is copied.
RUN uv sync --frozen --no-dev --extra onnx --no-install-project

COPY --chown=gateway:gateway src ./src
COPY --chown=gateway:gateway static ./static

RUN uv sync --frozen --no-dev --extra onnx

USER gateway
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

CMD ["/opt/venv/bin/voice-gateway"]
