#!/bin/sh
# Use a disposable project, never stop or erase the developer's running stack.
set -eu
cd "$(dirname "$0")/.."
export PATH="$PWD/.venv/bin:$PATH"
export LLM_PROVIDER=demo LLM_API_KEY='' CONTEXT_MESSAGES=20 CONVERSATION_TTL_DAYS=30
export API_PORT=${TEST_API_PORT:-18000} MCP_PORT=${TEST_MCP_PORT:-18001} AGENT_PORT=${TEST_AGENT_PORT:-18002}
export COMPOSE_PROJECT_NAME="domesly-check-$(python -c 'import uuid;print(uuid.uuid4().hex[:10])')"
case "${1:-}" in
    --benchmark)
        # Keep coverage tracing and previous test records out of latency samples.
        export COMPOSE_FILE=compose.yaml
        export DOMESLY_LOAD_SECONDS=${DOMESLY_LOAD_SECONDS:-180}
        ;;
    "")
        export COMPOSE_FILE=compose.yaml:compose.check.yaml
        WORK="$(mktemp -d "$PWD/.coverage-data-XXXXXXXX")"
        export REPORTS="$WORK/reports"
        mkdir "$REPORTS"
        export COVERAGE_FILE="$REPORTS/.coverage"
        # Writable by the unprivileged container UID. Files contain only execution counts.
        chmod 0777 "$REPORTS"
        ;;
    *) echo "Usage: scripts/check.sh [--benchmark]" >&2; exit 2 ;;
esac
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        docker compose logs --tail=80 --no-color >&2 || true
    fi
    docker compose down -v --remove-orphans >/dev/null 2>&1 || true
    docker image rm "$COMPOSE_PROJECT_NAME-app:local" "$COMPOSE_PROJECT_NAME-measured:local" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker compose config --quiet
docker compose up --build -d --wait --wait-timeout 120
if [ "${1:-}" = "--benchmark" ]; then
    python -m scripts.load_check
    exit 0
fi
coverage run -m pytest -q
python scripts/demo.py --restart
python scripts/recovery.py
if [ "${DOMESLY_LOAD_SECONDS:-0}" -gt 0 ]; then
    python -m scripts.load_check
fi
docker compose stop agent mcp api
coverage combine
coverage report --fail-under=95 --precision=2
mv "$REPORTS/.coverage" .coverage
rmdir "$REPORTS" "$WORK"
