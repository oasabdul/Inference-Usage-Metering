# Development

## Setup

```bash
git clone <repository-url>   # or use the existing checkout
cd inference-usage-metering
uv venv
uv pip install -e '.[dev]'
uv run usage-metering version
```

For a reproducible environment matching CI:

```bash
uv sync --locked --extra dev
```

Optional Redis dependency (only needed when testing Redis-specific code):

```bash
uv pip install -e '.[dev,redis]'
```

## Repository layout

```text
src/inference_usage_metering/
  config.py            YAML/env configuration and redaction
  logging_setup.py     JSON/text logging and context vars
  db.py                engines, sessions, Alembic verification
  models.py            SQLAlchemy models and UTC type
  schemas.py           event validation and denylist
  security.py          Argon2id keys and audit
  auth.py              authentication/scopes
  ratelimit.py         memory/Redis limiters
  ingest.py            idempotent insert and batch logic
  aggregations.py      SQL totals/grouping
  exports.py           streaming CSV/JSON
  retention.py         batched deletion
  middleware.py        request IDs, body limit, metrics
  metrics.py           Prometheus collectors
  api.py               HTTP routes
  app.py               app factory/lifespan/handlers
  cli.py               CLI
  demo.py              offline demo
  migrations/          Alembic env and versions
tests/unit/            pure logic and SQL aggregation/retention tests
tests/integration/     SQLite TestClient tests; PostgreSQL marked integration
tests/gpu/             reserved; no hardware tests in 0.1.0
examples/              configs, payloads, producer script, Compose stack
docs/                  operator and contributor documentation
```

## Coding conventions

- Python 3.11+; modern union types and `from __future__ import annotations` where
  helpful.
- Ruff line length 110, rules `E,F,I,B,UP` plus per-file FastAPI exceptions.
- Mypy runs on `src` with `check_untyped_defs`; add annotations to new code.
- FastAPI routes may be sync (`def`) to keep blocking SQLAlchemy work in the
  thread pool. Do not make blocking DB calls in async routes.
- Use the session dependency; do not create ad-hoc engines in routes.
- Always use UTC and half-open intervals.
- Never add a content column or accept content in metadata. The denylist is
  defence in depth, not a feature for storing prompts.
- Preserve the JSON error envelope and request IDs.
- Keep metric label cardinality bounded.

## Adding an endpoint

1. Add or extend a Pydantic request model in `schemas.py`.
2. Put query/validation logic in a service module (`aggregations.py`,
   `ingest.py`, etc.), not inline in the route.
3. Use `read_access`, `ingest_access`, or `admin_access` dependencies. These
   combine scope enforcement and rate limiting.
4. Enforce tenant selection via `resolve_filters` or an equivalent service
   function. Never rely only on a query parameter.
5. Add a structured log only with bounded fields.
6. Add a Prometheus metric only if it has bounded labels.
7. Document request/response/status codes in `docs/api.md`.
8. Add unit or TestClient tests, including a tenant-isolation case if data is
   involved.
9. Update the CHANGELOG.

## Database work

- Use SQLAlchemy 2.x typed ORM select statements.
- SQLite and PostgreSQL must both be supported. Verify date-bucket expressions
  in `aggregations._period_expression` if changing them.
- PostgreSQL sessions are pinned to UTC via libpq options.
- The SQLite UTC type binds naive UTC and attaches UTC on read.
- If you change schema, add a new Alembic revision; never mutate an applied one.
- Run migrations on a fresh SQLite database and, if available, a disposable
  PostgreSQL database.
- Keep `verify_schema()` fail-closed semantics.

### Creating a migration

```bash
uv run alembic revision -m "add example" --rev-id 0002_add_example
```

The packaged environment is under `src/inference_usage_metering/migrations`.
Review generated SQL, add constraints/indexes, test upgrade and downgrade, and
ensure package data includes new files (`.py` files are included automatically;
update `pyproject.toml` for new non-Python extension types).

## Privacy and logging rules

Before adding a log or metric:

- Could the field contain a prompt, completion, message, response body, API key,
  token, raw URL, or arbitrary user input? If yes, do not log it.
- Is the label bounded (a small fixed set)? If not, do not use it as a metric
  label.
- Does the error message echo the submitted value? Pydantic defaults often do
  through `input`; strip `input` and raw values before responding/logging.
- Does SQLAlchemy's exception text include parameters? Do not log full SQL or
  parameter values.
- Does the test fixture contain realistic sensitive data? Use synthetic values.

## Testing

```bash
uv run ruff check .
uv run mypy src
uv run pytest -m "not integration and not gpu" -q
uv run pytest tests/unit -q
uv run pytest tests/integration/test_ingest.py -q
uv run usage-metering demo
```

For PostgreSQL:

```bash
DATABASE_URL='postgresql://meter:password@127.0.0.1:5432/meter_test' \
  uv run pytest -m integration -q
```

Use only a disposable test database. Tests apply migrations but do not drop the
database; the provided PostgreSQL test cleans its own tenant rows.

## Demo

`demo.py` must remain fully offline:

- temporary or user-provided directory;
- SQLite file;
- migrations;
- keys created locally;
- `TestClient`, no network;
- synthetic events with duplicate and failed/cancelled/partial cases;
- reports and exports;
- no PostgreSQL/Redis/Docker/GPU.

When changing the demo, keep output deterministic except timestamps/IDs and keep
the synthetic-token warning visible.

## Release checklist

1. Tests, lint, mypy, demo pass.
2. Update `VERSION`, `pyproject.toml` version, and `CHANGELOG.md`.
3. Confirm docs and configuration reference match code.
4. Build wheel/sdist (`uv build`) and verify migrations are packaged.
5. Build the Docker image.
6. Tag `v<version>` if publishing; do not push remotes unless authorised.
7. Publish release notes from the changelog.
8. Check no secrets, databases, or generated output are staged.

## Commit hygiene

- Keep commits focused and messages imperative.
- Do not commit `.venv`, caches, SQLite files, exports, or secrets.
- Use local Git identity for this repository; do not alter global config.
- No remote is required for local development. This collection's build process
  explicitly avoids creating/pushing remotes.