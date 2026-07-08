#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

HOST="${BACKEND_HOST:-127.0.0.1}"
PORT="${BACKEND_PORT:-8000}"
FRONTEND_HOST="${FRONTEND_HOST:-127.0.0.1}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
BACKEND_URL="${BACKEND_URL:-http://${HOST}:${PORT}}"
FRONTEND_URL="${FRONTEND_URL:-http://${FRONTEND_HOST}:${FRONTEND_PORT}}"
FRONTEND_PROXY_HEALTH_URL="${FRONTEND_PROXY_HEALTH_URL:-${FRONTEND_URL}/api/health}"
BACKEND_HEALTH_URL="${BACKEND_HEALTH_URL:-${BACKEND_URL}/api/health}"
VITE_API_BASE="${VITE_API_BASE:-${BACKEND_URL}}"
VITE_WS_URL="${VITE_WS_URL:-ws://${HOST}:${PORT}/ws}"
BACKEND_CORS_ORIGINS="${BACKEND_CORS_ORIGINS:-${FRONTEND_URL},http://localhost:${FRONTEND_PORT}}"
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python3}"
DETACH_PYTHON="${DETACH_PYTHON:-python3}"
STATE_DIR="${STATE_DIR:-data/dev}"
LOG_DIR="${LOG_DIR:-data/logs}"
BACKEND_LOG="${LOG_DIR}/dev-backend.log"
FRONTEND_LOG="${LOG_DIR}/dev-frontend.log"
BACKEND_STARTED=0
FRONTEND_STARTED=0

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

require_pid_alive() {
  local name="$1"
  local pid_file="$2"
  local log="$3"
  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  if [ -z "$pid" ] || ! kill -0 "$pid" >/dev/null 2>&1; then
    echo "error: ${name} exited after reporting ready" >&2
    if [ -f "$log" ]; then
      echo "--- ${name} log tail (${log}) ---" >&2
      tail -60 "$log" >&2 || true
    fi
    return 1
  fi
}

require_port_free() {
  local name="$1"
  local host="$2"
  local port="$3"
  local url="$4"
  local port_env="$5"

  if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$port" -sTCP:LISTEN | grep -Fq "${host}:${port}"; then
    if ! is_up "$url"; then
      echo "error: ${name} port ${host}:${port} is already in use, but ${url} is not ready" >&2
      echo "Set ${port_env} to a free port or stop the process using ${port}." >&2
      lsof -nP -iTCP:"$port" -sTCP:LISTEN >&2 || true
      return 1
    fi
  fi
}

start_backend() {
  if is_up "$BACKEND_HEALTH_URL"; then
    echo "ok: backend already running (${BACKEND_HEALTH_URL})"
    return 0
  fi
  require_port_free "backend" "$HOST" "$PORT" "$BACKEND_HEALTH_URL" "BACKEND_PORT"
  echo "starting backend -> ${BACKEND_LOG}"
  if [ ! -x "$PYTHON_BIN" ]; then
    PYTHON_BIN="python3"
  fi
  "$DETACH_PYTHON" scripts/start_detached.py \
    --pid-file "${STATE_DIR}/backend.pid" \
    --log-file "$BACKEND_LOG" \
    --cwd "$PWD" \
    --env "PYTHONDONTWRITEBYTECODE=1" \
    --env "BACKEND_HOST=$HOST" \
    --env "BACKEND_PORT=$PORT" \
    --env "BACKEND_CORS_ORIGINS=$BACKEND_CORS_ORIGINS" \
    -- "$PYTHON_BIN" -m uvicorn backend.main:app \
      --host "$HOST" \
      --port "$PORT"
  BACKEND_STARTED=1
  wait_for "backend" "$BACKEND_HEALTH_URL" "$BACKEND_LOG"
  require_pid_alive "backend" "${STATE_DIR}/backend.pid" "$BACKEND_LOG"
}

start_frontend() {
  if is_up "$FRONTEND_URL"; then
    echo "ok: frontend already running (${FRONTEND_URL})"
  else
    require_port_free "frontend" "$FRONTEND_HOST" "$FRONTEND_PORT" "$FRONTEND_URL" "FRONTEND_PORT"
    echo "starting frontend -> ${FRONTEND_LOG}"
    "$DETACH_PYTHON" scripts/start_detached.py \
      --pid-file "${STATE_DIR}/frontend.pid" \
      --log-file "$FRONTEND_LOG" \
      --cwd "$PWD" \
      --env "FRONTEND_HOST=$FRONTEND_HOST" \
      --env "FRONTEND_PORT=$FRONTEND_PORT" \
      --env "VITE_API_BASE=$VITE_API_BASE" \
      --env "VITE_WS_URL=$VITE_WS_URL" \
      -- ./scripts/start_frontend.sh
    FRONTEND_STARTED=1
    wait_for "frontend" "$FRONTEND_URL" "$FRONTEND_LOG"
    require_pid_alive "frontend" "${STATE_DIR}/frontend.pid" "$FRONTEND_LOG"
  fi

  if ! is_up "$FRONTEND_PROXY_HEALTH_URL"; then
    echo "error: frontend cannot reach backend through ${FRONTEND_PROXY_HEALTH_URL}" >&2
    tail -40 "$FRONTEND_LOG" >&2 || true
    return 1
  fi
  echo "ok: frontend can reach backend through ${FRONTEND_PROXY_HEALTH_URL}"
}

start_backend
start_frontend
sleep 0.5
if [ "$BACKEND_STARTED" -eq 1 ]; then
  require_pid_alive "backend" "${STATE_DIR}/backend.pid" "$BACKEND_LOG"
fi
if [ "$FRONTEND_STARTED" -eq 1 ]; then
  require_pid_alive "frontend" "${STATE_DIR}/frontend.pid" "$FRONTEND_LOG"
fi

echo
echo "LengXiaobei is ready:"
echo "- Frontend: ${FRONTEND_URL}"
echo "- Backend:  ${BACKEND_URL}"
echo "- Health:   ${BACKEND_HEALTH_URL}"
echo
echo "Logs for processes started by this command:"
echo "- ${BACKEND_LOG}"
echo "- ${FRONTEND_LOG}"
echo
echo "Stop processes started by this command with: make dev-stop"
