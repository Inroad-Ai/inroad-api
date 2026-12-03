#!/usr/bin/env bash
# Run the complete local admin backend from one terminal.
#
# The API and arq worker remain separate processes because they have different
# responsibilities and queues, but this script owns both lifecycles so a
# developer starts and stops them with one command.
set -euo pipefail

cd "$(dirname "$0")/.."

port_open() {
  (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1
}

wait_for_port() {
  local port="$1" name="$2"
  for _ in $(seq 1 30); do
    port_open "$port" && return 0
    sleep 1
  done
  echo "$name did not become ready on port $port" >&2
  return 1
}

[[ -f .env ]] || { echo "inroad-api/.env is missing" >&2; exit 1; }
[[ -x .venv/bin/python ]] || { echo "run 'uv sync' in inroad-api first" >&2; exit 1; }

# Reuse each already-running local dependency and start only what is missing.
# This avoids duplicate port bindings when one service came from another
# Compose project.
missing_services=()
port_open 5432 || missing_services+=(postgres)
port_open 6379 || missing_services+=(redis)
if ((${#missing_services[@]})); then
  docker info >/dev/null 2>&1 || { echo "Docker is not running" >&2; exit 1; }
  docker compose up -d "${missing_services[@]}"
fi
wait_for_port 5432 PostgreSQL
wait_for_port 6379 Redis

if port_open 8003; then
  echo "port 8003 is already in use; stop the existing admin API first" >&2
  exit 1
fi
if pgrep -f '[a]rq app.jobs.admin_worker.WorkerSettings' >/dev/null 2>&1; then
  echo "an admin worker is already running; stop it first" >&2
  exit 1
fi

export INROAD_ADMIN_ENABLED=true

# Fail before starting either process if an admin secret/key is absent or
# accidentally shared with the public API identity.
ADMIN_QUEUE=$(
  .venv/bin/python -c \
    'from app.core.settings import settings; assert settings.admin_enabled; print(settings.admin_arq_queue_name)'
)
.venv/bin/alembic upgrade head

.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8003 &
ADMIN_API_PID=$!
.venv/bin/arq app.jobs.admin_worker.WorkerSettings &
ADMIN_WORKER_PID=$!

cleanup() {
  trap - EXIT INT TERM
  echo
  echo "Stopping the admin API and admin worker..."
  kill "$ADMIN_API_PID" "$ADMIN_WORKER_PID" 2>/dev/null || true
  wait "$ADMIN_API_PID" "$ADMIN_WORKER_PID" 2>/dev/null || true
}
trap cleanup EXIT  
trap 'exit 130' INT TERM

echo "Admin backend is running from one command:"
echo "  API:    http://127.0.0.1:8003"
echo "  Worker: $ADMIN_QUEUE"
echo "Run 'pnpm dev' in inroad-admin, then open http://127.0.0.1:3001/login"
echo "Ctrl-C stops the complete admin backend."

set +e
wait -n "$ADMIN_API_PID" "$ADMIN_WORKER_PID"
status=$?
set -e
exit "$status"
