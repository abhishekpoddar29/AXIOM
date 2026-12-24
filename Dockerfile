# Pinned multi-platform image indexes; update deliberately with compatibility checks.
FROM --platform=$BUILDPLATFORM node:24.18.0-bookworm-slim@sha256:6f7b03f7c2c8e2e784dcf9295400527b9b1270fd37b7e9a7285cf83b6951452d AS frontend
WORKDIR /frontend
COPY ui/package.json ui/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY ui ./
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df AS base
COPY --from=ghcr.io/astral-sh/uv:0.12.0@sha256:606e70c71c852d03f611b1e56a195d08648507018a7057fab82c4974c4eae105 /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=300 \
    UV_HTTP_RETRIES=5 \
    UV_CONCURRENT_DOWNLOADS=4 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    HOME=/data \
    XDG_CACHE_HOME=/data/cache \
    AXIOM_CONFIG=/app/config.toml \
    AXIOM_DATA_DIR=/data \
    AXIOM_HOST=0.0.0.0 \
    AXIOM_PORT=7860 \
    LANGSMITH_TRACING=false \
    ANONYMIZED_TELEMETRY=false \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    DO_NOT_TRACK=1

WORKDIR /app
RUN groupadd --gid 10001 axiom \
    && useradd --uid 10001 --gid 10001 --home-dir /data --no-create-home --shell /usr/sbin/nologin axiom \
    && mkdir -p /data \
    && chown 10001:10001 /data

COPY pyproject.toml uv.lock ./

# The test image has its own dependency environment and contains only repository tests.
FROM base AS test
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --group dev --extra memory --no-install-project
COPY README.md config.toml ./
COPY src ./src
COPY skills ./skills
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --group dev --extra memory --no-editable
COPY tests ./tests
USER 10001:10001
CMD ["python", "-m", "pytest", "-q", "-o", "cache_dir=/tmp/pytest-cache"]

# Slim beta distribution image: keeps LangMem cross-chat memory, omits heavy local ONNX fastembed.
FROM base AS runtime-beta
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --no-dev --extra memory-lite --no-install-project
COPY README.md config.toml ./
COPY src ./src
COPY skills ./skills
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --no-dev --extra memory-lite --no-editable
COPY --from=frontend /frontend/dist /app/ui/dist
LABEL org.opencontainers.image.source="https://github.com/abhishekpoddar29/AXIOM" \
      org.opencontainers.image.description="AXIOM local-first AI engineering workspace (slim beta runtime)"
USER 10001:10001
EXPOSE 7860
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; response = urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('AXIOM_PORT', '7860') + '/healthz', timeout=3); response.close()"]
CMD ["python", "-m", "axiom"]

# The final/default target contains full local production dependencies.
FROM base AS runtime
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --no-dev --extra memory --no-install-project
COPY README.md config.toml ./
COPY src ./src
COPY skills ./skills
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_CACHE_DIR=/root/.cache/uv uv sync --frozen --no-dev --extra memory --no-editable
COPY --from=frontend /frontend/dist /app/ui/dist
LABEL org.opencontainers.image.source="https://github.com/abhishekpoddar29/AXIOM" \
      org.opencontainers.image.description="AXIOM local-first AI engineering workspace"
USER 10001:10001
EXPOSE 7860
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; response = urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('AXIOM_PORT', '7860') + '/healthz', timeout=3); response.close()"]
CMD ["python", "-m", "axiom"]
