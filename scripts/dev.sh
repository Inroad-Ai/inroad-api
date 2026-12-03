#!/usr/bin/env bash
# Starts everything the API needs locally in one command: Postgres + Redis
# (via docker-compose), the FastAPI app, and the arq worker.
#
# The arq worker is easy to forget - it's a separate process from uvicorn,
# and without it a company-match run ("Job Run") sits in Redis forever,
# never processed. The frontend then polls a run that structurally cannot
# ever finish. This script exists so that's not a step anyone has to
# remember.
set -euo pipefail

cd "$(dirname "$0")/.."

port_open() {
  (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1
}

redis_ready() {
  command -v redis-cli >/dev/null 2>&1 \
    && redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1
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

# Reuse a locally managed PostgreSQL or Redis instance when it is already
# listening. Docker starts only dependencies that are genuinely absent, so a
# local Redis on :6379 never conflicts with the Compose port mapping.
missing_services=()
port_open 5432 || missing_services+=(postgres)
redis_ready || port_open 6379 || missing_services+=(redis)
if ((${#missing_services[@]})); then
  docker compose -f docker-compose.yml up -d "${missing_services[@]}"
fi
wait_for_port 5432 PostgreSQL
wait_for_port 6379 Redis

source .venv/bin/activate

uvicorn app.main:app --reload --port 8000 &
UVICORN_PID=$!

arq app.jobs.worker.WorkerSettings &
WORKER_PID=$!

cleanup() {
  echo ""
  echo "Stopping uvicorn and the arq worker..."
  kill "$UVICORN_PID" "$WORKER_PID" 2>/dev/null || true
  wait "$UVICORN_PID" "$WORKER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "uvicorn (pid $UVICORN_PID) and the arq worker (pid $WORKER_PID) are running."
echo "Ctrl-C stops both."
wait
