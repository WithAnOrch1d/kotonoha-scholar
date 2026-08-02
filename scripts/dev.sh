#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"
API_HOST_VALUE="${API_HOST:-127.0.0.1}"
API_PORT_VALUE="${API_PORT:-8000}"
WEB_HOST_VALUE="${WEB_HOST:-127.0.0.1}"
WEB_PORT_VALUE="${WEB_PORT:-5173}"

if [[ ! -x "$PYTHON_BIN" || ! -d "$PROJECT_ROOT/apps/web/node_modules" ]]; then
  echo "Dependencies are missing. Run 'make setup' first." >&2
  exit 1
fi

assert_port_available() {
  "$PYTHON_BIN" - "$1" "$2" <<'PY'
import socket
import sys

host = sys.argv[1]
port = int(sys.argv[2])
family = socket.AF_INET6 if ":" in host else socket.AF_INET

with socket.socket(family, socket.SOCK_STREAM) as probe:
    try:
        probe.bind((host, port))
    except OSError as error:
        print(f"Cannot start: {host}:{port} is unavailable ({error}).", file=sys.stderr)
        print("Stop the existing development server or choose another API_PORT/WEB_PORT.", file=sys.stderr)
        raise SystemExit(2) from None
PY
}

assert_port_available "$API_HOST_VALUE" "$API_PORT_VALUE"
assert_port_available "$WEB_HOST_VALUE" "$WEB_PORT_VALUE"

cleanup() {
  local exit_code=$?
  trap - EXIT INT TERM
  kill "${API_PID:-}" "${WEB_PID:-}" 2>/dev/null || true
  wait "${API_PID:-}" "${WEB_PID:-}" 2>/dev/null || true
  exit "$exit_code"
}
trap cleanup EXIT INT TERM

echo "API: http://$API_HOST_VALUE:$API_PORT_VALUE"
echo "Web: http://$WEB_HOST_VALUE:$WEB_PORT_VALUE"

(
  cd "$PROJECT_ROOT"
  exec "$PYTHON_BIN" -m uvicorn kotonoha_api.main:app \
    --host "$API_HOST_VALUE" \
    --port "$API_PORT_VALUE" \
    --reload \
    --reload-dir apps/api/src
) &
API_PID=$!

(
  cd "$PROJECT_ROOT/apps/web"
  exec npm run dev -- --host "$WEB_HOST_VALUE" --port "$WEB_PORT_VALUE" --strictPort
) &
WEB_PID=$!

wait -n "$API_PID" "$WEB_PID"
