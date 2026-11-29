#!/usr/bin/env bash
# Evolutyz Blog Writing Agent: one-command LOCAL demo environment.
#
#   scripts/demo/demo.sh start     # isolated API (127.0.0.1:8099, dev identity ON) + local frontend (127.0.0.1:3100)
#   scripts/demo/demo.sh status
#   scripts/demo/demo.sh stop
#   scripts/demo/demo.sh logs [api|web]
#
# SECURITY MODEL
#   * Development-header authentication is enabled ONLY inside the throw-away container "evolutyz-demo-api", which is
#     published on 127.0.0.1 only. The normally running backend (evolutyz-backend, port 8005) is never touched and keeps
#     dev auth OFF; `start` proves that with a probe and refuses to continue if the live backend accepts dev headers.
#   * The demo API uses the same development database and the same governance rules (approval, usage permission,
#     provenance, separation of duties). It reads OPENROUTER_API_KEY / model names from the project's .env through
#     scripts/compose.sh; this script never reads or prints them.
#   * Nothing here approves or publishes anything.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STATE="${HOME}/.config/evolutyz/demo"
API_NAME="evolutyz-demo-api"
API_PORT="${DEMO_API_PORT:-8099}"
WEB_PORT="${DEMO_WEB_PORT:-3100}"
LIVE_PORT="${LIVE_BACKEND_PORT:-8005}"
API_URL="http://127.0.0.1:${API_PORT}"
WEB_URL="http://127.0.0.1:${WEB_PORT}"

die()  { echo "demo: $*" >&2; exit 1; }
port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

live_backend_rejects_dev_headers() {
  # the normal backend must answer 401 (or be down); a 200 would mean dev auth is on there
  local code
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 -H 'X-Dev-User-Id: probe' -H 'X-Dev-Roles: content_editor' \
          "http://127.0.0.1:${LIVE_PORT}/api/v1/blog/drafts" || true)"
  [ "$code" != "200" ]
}

cmd_start() {
  command -v docker >/dev/null || die "docker is required"
  command -v npx >/dev/null || die "node/npm (npx) is required"
  docker info >/dev/null 2>&1 || die "docker is not running"
  live_backend_rejects_dev_headers || die "the normal backend (port ${LIVE_PORT}) accepts dev headers; refusing to continue"
  docker image inspect evolutyz-ai-platform-backend:latest >/dev/null 2>&1 || die "backend image missing (build it first: scripts/compose.sh build backend)"
  docker ps -a --format '{{.Names}}' | grep -qx "${API_NAME}" && die "${API_NAME} already exists (run: $0 stop)"
  port_busy "${API_PORT}" && die "port ${API_PORT} is in use"
  port_busy "${WEB_PORT}" && die "port ${WEB_PORT} is in use"
  mkdir -p "${STATE}"; chmod 700 "${STATE}"

  echo "-> starting isolated demo API on ${API_URL} (dev identity enabled ONLY here)"
  "${ROOT}/scripts/compose.sh" run -d --rm --no-deps --name "${API_NAME}" -p "127.0.0.1:${API_PORT}:8000" \
      -e DEV_AUTH_ENABLED=true -e ENVIRONMENT=development -e "LLM_MAX_RETRIES=${DEMO_LLM_MAX_RETRIES:-1}" \
      -e "BACKEND_CORS_ORIGINS=[\"http://127.0.0.1:${WEB_PORT}\",\"http://localhost:${WEB_PORT}\"]" backend >/dev/null
  for _ in $(seq 1 40); do
    curl -s --max-time 2 "${API_URL}/api/v1/health" >/dev/null 2>&1 && break; sleep 1
  done
  curl -s --max-time 2 "${API_URL}/api/v1/health" >/dev/null 2>&1 || { docker logs --tail 20 "${API_NAME}" 2>&1 | tail -20; die "demo API did not start"; }

  echo "-> starting local frontend on ${WEB_URL}"
  [ -d "${ROOT}/frontend/node_modules" ] || (cd "${ROOT}/frontend" && npm ci --no-audit --no-fund)
  (cd "${ROOT}/frontend" && NEXT_PUBLIC_API_URL="${API_URL}" NEXT_PUBLIC_DEMO_LABEL="${DEMO_LABEL:-}" NEXT_TELEMETRY_DISABLED=1 \
      nohup npx next dev -H 127.0.0.1 -p "${WEB_PORT}" > "${STATE}/web.log" 2>&1 & echo $! > "${STATE}/web.pid")
  for _ in $(seq 1 60); do
    curl -s -o /dev/null --max-time 2 "${WEB_URL}/blog" && break; sleep 1
  done
  [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "${WEB_URL}/blog")" = "200" ] || die "frontend did not come up (see: $0 logs web)"

  echo
  echo "Demo is ready"
  echo "  Blog Writer UI : ${WEB_URL}/blog      (dev identity bar at the top: editor / reviewer)"
  echo "  Demo API       : ${API_URL}/api/v1/health"
  echo "  Normal backend : http://127.0.0.1:${LIVE_PORT} (dev auth OFF, untouched)"
  echo "  Reviewer tools : python3 scripts/demo/review.py --help"
  echo "  Stop           : $0 stop"
}

cmd_stop() {
  if [ -f "${STATE}/web.pid" ]; then
    pid="$(cat "${STATE}/web.pid")"
    # stop the dev server and its children (next spawns a child process)
    pkill -P "${pid}" 2>/dev/null || true; kill "${pid}" 2>/dev/null || true; rm -f "${STATE}/web.pid"
  fi
  pkill -f "next dev -H 127.0.0.1 -p ${WEB_PORT}" 2>/dev/null || true
  docker ps -a --format '{{.Names}}' | grep -qx "${API_NAME}" && docker stop "${API_NAME}" >/dev/null && echo "stopped ${API_NAME}"
  echo "demo environment stopped"
}

cmd_status() {
  printf 'demo API   : '; curl -s --max-time 3 "${API_URL}/api/v1/health" >/dev/null 2>&1 && echo "up (${API_URL})" || echo "down"
  printf 'demo web   : '; [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "${WEB_URL}/blog" 2>/dev/null)" = "200" ] && echo "up (${WEB_URL}/blog)" || echo "down"
  printf 'live backend rejects dev headers: '; live_backend_rejects_dev_headers && echo "yes (correct)" || echo "NO (investigate!)"
}

cmd_logs() {
  case "${1:-api}" in
    api) docker logs --tail 80 "${API_NAME}" 2>&1 ;;
    web) tail -n 80 "${STATE}/web.log" ;;
    *) die "logs api|web" ;;
  esac
}

case "${1:-}" in
  start) cmd_start ;; stop) cmd_stop ;; status) cmd_status ;; logs) shift; cmd_logs "$@" ;;
  *) echo "usage: $0 start|stop|status|logs [api|web]"; exit 2 ;;
esac
