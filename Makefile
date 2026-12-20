.PHONY: setup up demo check lint test down benchmark

setup:
	uv sync --locked

up:
	docker compose up --build -d --wait

demo:
	python3 scripts/demo.py

check: setup lint
	scripts/check.sh

lint:
	uv run --frozen ruff check .
	uv run --frozen ruff format --check .
	uv run --frozen mypy app scripts

test:
	uv run --frozen pytest -m 'not integration' -q

down:
	docker compose down

benchmark: setup
	scripts/check.sh --benchmark
