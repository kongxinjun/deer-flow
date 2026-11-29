#!/bin/bash
# Usage: hunt/gateway.sh <workdir> [port]  -- isolated Gateway; never touches the owner's 8001 stack.
# Secrets come from the owner's .env at runtime only (DF_ENV_FILE); nothing is written to disk.
set -e
W=${1:?workdir}; PORT=${2:-8101}
HERE=$(cd "$(dirname "$0")/.." && pwd)
set -a; source "${DF_ENV_FILE:-/Users/zwx/LearnSpace/deer-flow/.env}"; set +a
export LANGFUSE_TRACING=${HUNT_TRACING:-true}
export DEER_FLOW_ENV=${HUNT_TAG:-hunt-2026-11-28}
export DEER_FLOW_CONFIG_PATH=$W/config.yaml DEER_FLOW_HOME=$W/home PYTHONIOENCODING=utf-8 PYTHONUTF8=1
mkdir -p "$DEER_FLOW_HOME"
cd "$HERE/backend"
exec .venv/bin/python -c "import uvicorn; uvicorn.run('app.gateway.app:app', host='127.0.0.1', port=$PORT)"
