.PHONY: install lock format lint typecheck test test-integration migrate demo build docker-build clean

install:
	uv venv
	uv pip install -e '.[dev]'

lock:
	uv lock

format:
	uv run ruff format .

lint:
	uv run ruff check .

typecheck:
	uv run mypy src

test:
	uv run pytest -m "not integration and not gpu" -q

test-integration:
	@test -n "$$DATABASE_URL" || (echo "DATABASE_URL must point at a disposable PostgreSQL database" >&2; exit 1)
	uv run pytest -m "integration and not gpu" -q

migrate:
	uv run usage-metering migrate --config $${METERING_CONFIG_FILE:-examples/config.yaml}

demo:
	uv run usage-metering demo

build:
	uv run python -m build

docker-build:
	docker build -t inference-usage-metering:0.1.0 .

clean:
	rm -rf build dist .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov
	find . -type d -name __pycache__ -prune -exec rm -rf {} +