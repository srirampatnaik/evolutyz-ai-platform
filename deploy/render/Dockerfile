# Single-container hosted image for Render Free: Next.js (public, $PORT) + FastAPI (loopback only).
# Build from the REPOSITORY ROOT:   docker build -f deploy/render/Dockerfile -t evolutyz-hosted .
# No source is mounted at run time, no dev dependencies, no Celery / Redis / Playwright / LangChain.
# syntax=docker/dockerfile:1

FROM node:20-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Build-time constants: same-origin API, cookie sessions, Early Access banner. (They cannot be changed at run time.)
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_AUTH_MODE=session NEXT_PUBLIC_EARLY_ACCESS=1 NEXT_PUBLIC_API_URL=
RUN npm run build && mkdir -p public

FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2 \
    ENVIRONMENT=production DEPLOYMENT_MODE=hosted BACKEND_INTERNAL_PORT=8000
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home app
COPY --from=web /usr/local/bin/node /usr/local/bin/node
WORKDIR /app
COPY backend/requirements-hosted.txt /tmp/requirements-hosted.txt
RUN pip install -r /tmp/requirements-hosted.txt
COPY backend/app /app/backend/app
COPY --from=web --chown=app:app /web/.next/standalone /app/web
COPY --from=web --chown=app:app /web/.next/static /app/web/.next/static
COPY --from=web --chown=app:app /web/public /app/web/public
COPY deploy/render/supervisor.py /app/supervisor.py
RUN chown -R app:app /app/backend
USER app
# Render sets PORT (default 10000). Only the Next.js server listens on it; FastAPI binds 127.0.0.1:8000.
EXPOSE 10000
CMD ["python", "/app/supervisor.py"]
