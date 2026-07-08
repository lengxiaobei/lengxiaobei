#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

HOST="${BACKEND_HOST:-127.0.0.1}"
PORT="${BACKEND_PORT:-8000}"
FRONTEND_URL="${FRONTEND_URL:-http://127.0.0.1:5173}"
BACKEND_HEALTH_URL="${BACKEND_HEALTH_URL:-http://${HOST}:${PORT}/api/health}"
STATE_DIR="data/dev"
LOG_DIR="data/logs"
BACKEND_LOG="${LOG_DIR}/dev-backend.log"
FRONTEND_LOG="${LOG_DIR}/dev-frontend.log"

mkdir -p "$STATE_DIR" "$LOG_DIR"

is_up() {
  curl -fsS -m 2 "$1" >/dev/null 2>&1
}

wait_for() {
  local name="$1"
  local url="$2"
  local log="$3"
  local i
  for i in $(seq 1 60); do
    if is_up "$url"; then
      echo "ok: ${name} is ready (${url})"
      return 0
    fi
    sleep 0.5
  done
  echo "error: ${name} did not become ready: ${url}" >&2
  if [ -f "$log" ]; then
    echo "--- ${name} log tail (${log}) ---" >&2
    tail -40 "$log" >&2 || true
  fi
  return 1
}

start_backend() {
  if is_up "$BACKEND_HEALTH_URL"; then
    echo "ok: backend already running (${BACKEND_HEALTH_URL})"
    return 0
  fi
  echo "starting backend -> ${BACKEND_LOG}"
  ./scripts/start_backend.sh >"$BACKEND_LOG" 2>&1 &
  echo "$!" >"${STATE_DIR}/backend.pid"
  wait_for "backend" "$BACKEND_HEALTH_URL" "$BACKEND_LOG"
}

start_frontend() {
  if is_up "$FRONTEND_URL"; then
    echo "ok: frontend already running (${FRONTEND_URL})"
    return 0
  fi
  echo "starting frontend -> ${FRONTEND_LOG}"
  ./scripts/start_frontend.sh >"$FRONTEND_LOG" 2>&1 &
  echo "$!" >"${STATE_DIR}/frontend.pid"
  wait_for "frontend" "$FRONTEND_URL" "$FRONTEND_LOG"
}

start_backend
start_frontend

echo
echo "LengXiaobei is ready:"
echo "- Frontend: ${FRONTEND_URL}"
echo "- Backend:  http://${HOST}:${PORT}"
echo "- Health:   ${BACKEND_HEALTH_URL}"
echo
echo "Logs for processes started by this command:"
echo "- ${BACKEND_LOG}"
echo "- ${FRONTEND_LOG}"
echo
echo "Stop processes started by this command with: make dev-stop"
