# Stage 1: Build React/Vite frontend
FROM node:22-alpine AS web-builder
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: Slim Python 3.12 runtime with uv
FROM python:3.12-slim AS runtime
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        libcairo2 \
        libffi8 \
        libgdk-pixbuf-2.0-0 \
        libglib2.0-0 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libpangoft2-1.0-0 \
        fonts-dejavu-core \
        fonts-liberation \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv \
    && groupadd --gid 1000 vernier \
    && useradd --uid 1000 --gid 1000 --create-home vernier \
    && mkdir -p /data \
    && chown vernier:vernier /data

COPY pyproject.toml uv.lock readme.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src/ ./src/
COPY config/ ./config/
COPY alembic.ini ./
COPY alembic/ ./alembic/
RUN uv sync --frozen --no-dev --no-editable

COPY --from=web-builder /app/web/dist ./web/dist

ENV OMNI_DATA_DIR=/data \
    OMNI_CONFIG_DIR=/app/config \
    XDG_CACHE_HOME=/tmp/.cache \
    XDG_CONFIG_HOME=/tmp/.config \
    PATH="/app/.venv/bin:$PATH"

USER vernier
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

CMD ["omni-bi", "serve", "--host", "0.0.0.0", "--port", "8000"]
