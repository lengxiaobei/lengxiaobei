#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

STATE_DIR="${STATE_DIR:-data/dev}"

stop_pid() {
  local name="$1"
  local pid_file="${STATE_DIR}/${name}.pid"
  if [ ! -f "$pid_file" ]; then
    echo "skip: no ${name} pid file"
    return 0
  fi

  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  rm -f "$pid_file"
  if [ -z "$pid" ]; then
    echo "skip: empty ${name} pid file"
    return 0
  fi

  if kill -0 "$pid" >/dev/null 2>&1; then
    kill "$pid" >/dev/null 2>&1 || true
    echo "stopped ${name} (${pid})"
  else
    echo "skip: ${name} process already stopped (${pid})"
  fi
}

stop_pid frontend
stop_pid backend

echo "Done. Services started outside make dev may still be running."
