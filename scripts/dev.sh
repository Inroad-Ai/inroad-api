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

docker compose -f ../docker-compose.yml up -d postgres redis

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
