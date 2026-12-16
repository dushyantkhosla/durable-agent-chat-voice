# syntax=docker/dockerfile:1

# ---------- build stage ----------
FROM node:22-slim AS build
WORKDIR /app
COPY app/package.json app/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY app/ ./
RUN npm run build

# ---------- production dependencies ----------
FROM node:22-slim AS prod-deps
WORKDIR /app
COPY app/package.json app/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund

# ---------- runtime stage ----------
FROM node:22-slim AS runtime

# Essential CLI surface only — no extra runtimes or package managers in the base blueprint.
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    jq \
    git \
    ripgrep \
    procps \
    coreutils \
  && rm -rf /var/lib/apt/lists/*

# Non-root user (UID/GID 1000 matches the usual first host user for bind mounts).
RUN (userdel -r node 2>/dev/null || true) \
  && (groupdel node 2>/dev/null || true) \
  && useradd -m -u 1000 -U -s /bin/bash agent

WORKDIR /app
ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    PORT=3000 \
    WORKSPACE_DIR=/workspace \
    DATA_DIR=/data \
    PATH="/workspace/bin:${PATH}"

COPY --from=prod-deps /app/node_modules ./node_modules
COPY --from=build /app/build ./build
COPY --from=build /app/package.json ./

# Default workspace baked into the image; compose bind-mounts overlay it.
COPY --chown=agent:agent workspace/ /workspace/
RUN mkdir -p /data /workspace/artifacts \
  && chown -R agent:agent /data /workspace \
  && (chmod +x /workspace/bin/* 2>/dev/null || true)

USER agent
EXPOSE 3000

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
  CMD curl -fsS http://127.0.0.1:3000/api/health || exit 1

# Single process: SvelteKit adapter-node BFF + Pi Durable Harness + SQLite owner.
CMD ["node", "build"]
