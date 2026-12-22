#!/bin/sh
# Use a disposable project, never stop or erase the developer's running stack.
set -eu
cd "$(dirname "$0")/.."
export PATH="$PWD/.venv/bin:$PATH"
WORK=''
# Never load an operator's directory into the disposable test stack.
export DOMESLY_ACCOUNTS=''
export CONTEXT_MESSAGES=20 CONVERSATION_TTL_DAYS=30
if [ "${1:-}" = "--benchmark-live" ]; then
    : "${LLM_BASE_URL:?Export a trusted endpoint for live synthetic data}"
    : "${LLM_MODEL:?Export the model ID}"
    : "${LLM_API_KEY:?Export the provider credential}"
    export LLM_PROVIDER=live DOMESLY_LOAD_SECONDS=${DOMESLY_LOAD_SECONDS:-2}
else
    export LLM_PROVIDER=demo LLM_API_KEY=''
fi
export API_PORT=${TEST_API_PORT:-18000} MCP_PORT=${TEST_MCP_PORT:-18001} AGENT_PORT=${TEST_AGENT_PORT:-18002}
export COMPOSE_PROJECT_NAME="domesly-check-$(python -c 'import uuid;print(uuid.uuid4().hex[:10])')"
case "${1:-}" in
    --benchmark-replicas|--benchmark-capacity)
        export COMPOSE_FILE=docker-compose.yml:tests/compose/replicas.yaml
        export DOMESLY_LOAD_SECONDS=${DOMESLY_LOAD_SECONDS:-180}
        ;;
    --benchmark|--benchmark-live|--benchmark-history)
        # Keep coverage tracing and previous test records out of latency samples.
        export COMPOSE_FILE=docker-compose.yml
        export DOMESLY_LOAD_SECONDS=${DOMESLY_LOAD_SECONDS:-180}
        ;;
    "")
        export COMPOSE_FILE=docker-compose.yml:tests/compose/coverage.yaml
        WORK="$(mktemp -d "$PWD/.coverage-data-XXXXXXXX")"
        export REPORTS="$WORK/reports"
        mkdir "$REPORTS"
        export COVERAGE_FILE="$REPORTS/.coverage"
        # Writable by the unprivileged container UID. Files contain only execution counts.
        chmod 0777 "$REPORTS"
        ;;
    *) echo "Usage: scripts/check.sh [--benchmark|--benchmark-live|--benchmark-history|--benchmark-replicas|--benchmark-capacity]" >&2; exit 2 ;;
esac
cleanup() {
    status=$?
    if [ "$status" -ne 0 ]; then
        docker compose logs --tail=80 --no-color >&2 || true
    fi
    docker compose down -v --remove-orphans >/dev/null 2>&1 || true
    if [ -n "$WORK" ]; then
        rm -f "$WORK/reports/.coverage" "$WORK/reports/.coverage."*
        rmdir "$WORK/reports" "$WORK" 2>/dev/null || true
    fi
    docker image rm "$COMPOSE_PROJECT_NAME-app:local" "$COMPOSE_PROJECT_NAME-measured:local" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker compose config --quiet
docker compose up --build -d --wait --wait-timeout 120
if [ "${1:-}" = "--benchmark-history" ]; then
    python -m scripts.history_check
    exit 0
fi
if [ -z "$WORK" ]; then
    if [ "${1:-}" = "--benchmark-capacity" ]; then
        python -m scripts.capacity_check
    elif [ "${1:-}" = "--benchmark-replicas" ]; then
        python -m scripts.load_check --replicas
    else
        python -m scripts.load_check
    fi
    exit 0
fi
coverage run -m pytest -q
# Keep independent workload phases from consuming each other's rolling budgets.
# Only the disposable PostgreSQL project is eligible for this test reset.
reset_test_budgets() {
    python -c 'from scripts.recovery import admin_sql
admin_sql("DELETE FROM request_budgets")'
}
reset_test_budgets
DOMESLY_TOKEN="$(docker compose run --rm -T --no-deps bootstrap token Alice)" \
    python -m scripts.evaluate \
        --api-url "http://127.0.0.1:$API_PORT" \
        --mcp-url "http://127.0.0.1:$MCP_PORT" \
        --agent-url "http://127.0.0.1:$AGENT_PORT"
if [ "${DOMESLY_BROWSER_INTEGRATION:-0}" = 1 ]; then
    reset_test_budgets
    DOMESLY_BROWSER_TOKEN="$(docker compose run --rm -T --no-deps bootstrap token Alice)" \
        npm --prefix frontend run e2e
    reset_test_budgets
fi
python scripts/demo.py --restart
python scripts/recovery.py
if [ "${DOMESLY_LOAD_SECONDS:-0}" -gt 0 ]; then
    reset_test_budgets
    python -m scripts.load_check
fi
docker compose stop agent mcp api
coverage combine
coverage report --fail-under=95 --precision=2
mv "$REPORTS/.coverage" .coverage
