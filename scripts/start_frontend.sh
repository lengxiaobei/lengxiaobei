#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../frontend"

HOST="${FRONTEND_HOST:-127.0.0.1}"
PORT="${FRONTEND_PORT:-5173}"

if [ -x "./node_modules/.bin/vite" ]; then
  exec ./node_modules/.bin/vite --host "$HOST" --port "$PORT" --strictPort
fi

exec npm run dev -- --host "$HOST" --port "$PORT" --strictPort
