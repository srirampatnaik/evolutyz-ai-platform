#!/usr/bin/env bash
# MOCK-provider environment for verifying the UI without any paid call.
#   scripts/demo/mock.sh start | stop | status
# API  : 127.0.0.1:8098 (container evolutyz-mock-api; same scratch database, fake writing model + fake images)
# Web  : 127.0.0.1:3101 (separate Next dev server, own build directory .next-mock)
# The real demo (3100 / 8099) is never touched. Stops only what it started, by exact name / pid file.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STATE="${HOME}/.config/evolutyz/demo"; API=evolutyz-mock-api
case "${1:-}" in
  start)
    docker ps -a --format '{{.Names}}' | grep -qx "$API" && { echo "already exists (run stop)"; exit 1; }
    POSTGRES_DB="${MOCK_DB:-evolutyz_scratch_demo}" "$ROOT/scripts/compose.sh" run -d --rm --no-deps --name "$API" -p 127.0.0.1:8098:8000 \
      -v "$ROOT/backend/app:/app/app:ro" -v "$ROOT/scripts/demo/mock_api.py:/app/mock_api.py:ro" \
      -e DEV_AUTH_ENABLED=true -e ENVIRONMENT=development -e 'BACKEND_CORS_ORIGINS=["http://127.0.0.1:3101","http://localhost:3101"]' \
      backend uvicorn mock_api:app --host 0.0.0.0 --port 8000 >/dev/null
    for _ in $(seq 1 40); do curl -s --max-time 2 http://127.0.0.1:8098/api/v1/health >/dev/null && break; sleep 1; done
    mkdir -p "$STATE"
    (cd "$ROOT/frontend" && NEXT_DIST_DIR=.next-mock NEXT_PUBLIC_API_URL=http://127.0.0.1:8098 NEXT_TELEMETRY_DISABLED=1 \
      NEXT_PUBLIC_DEMO_LABEL="MOCK PROVIDERS: fake writing model and fake images, no paid calls. Content is NOT real." \
      nohup npx next dev -H 127.0.0.1 -p 3101 > "$STATE/mock-web.log" 2>&1 & echo $! > "$STATE/mock-web.pid")
    echo "mock UI: http://127.0.0.1:3101/blog   mock API: http://127.0.0.1:8098" ;;
  stop)
    docker ps -a --format '{{.Names}}' | grep -qx "$API" && docker stop "$API" >/dev/null && echo "stopped $API"
    if [ -f "$STATE/mock-web.pid" ]; then pid="$(cat "$STATE/mock-web.pid")"; pkill -P "$pid" 2>/dev/null || true; kill "$pid" 2>/dev/null || true; rm -f "$STATE/mock-web.pid"; fi ;;
  status)
    printf 'mock API: '; curl -s --max-time 3 http://127.0.0.1:8098/api/v1/health >/dev/null && echo up || echo down
    printf 'mock web: '; [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:3101/blog)" = 200 ] && echo up || echo down ;;
  *) echo "usage: $0 start|stop|status"; exit 2 ;;
esac
