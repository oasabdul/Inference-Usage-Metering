# Testing

## Default command

```bash
uv run ruff check .
uv run pytest -m "not integration" -q
```

The default suite uses only:

- Python 3.11+;
- SQLite files in pytest temporary directories;
- FastAPI `TestClient` with the real packaged Alembic migration;
- cheap Argon2id parameters in test configuration.

It requires **no PostgreSQL, Redis, Docker, network, or GPU**.

Run the demo separately:

```bash
uv run usage-metering demo
```

## Markers

| Marker | Meaning | Default |
|---|---|---|
| `integration` | Requires external PostgreSQL via `DATABASE_URL` | Excluded |
| `gpu` | Requires NVIDIA hardware; none in 0.1.0 | Excluded |

The parent collection uses `pytest -m "not integration and not gpu"`; the
repository's default command is equivalent because it has no GPU tests.

## Test layout

```text
tests/unit/
  test_ids.py            identifier formats
  test_config.py         YAML, env precedence, interpolation, redaction
  test_schemas.py        schema/token/timestamp/denylist/metadata rules
  test_security.py       Argon2id, key lifecycle, audit
  test_ratelimit.py      sliding window, bounded memory, fail-open/closed
  test_aggregation.py    SQL totals, coverage, status/token rules, grouping
  test_retention.py      batched deletion, dry run, audit preservation
  test_exports.py        stable columns, serialization, filenames
  test_cli.py            version, validate, migrate, create-key, export

tests/integration/
  test_system.py         health/ready/metrics, migrations, DB unavailable
  test_ingest.py         single/duplicate/batch/atomic/tenant/denylist/limits
  test_auth.py           scopes, expiry/revocation, key administration, logs
  test_usage.py          totals/daily/monthly/models/keys/customers, pagination
  test_exports.py        CSV/JSON envelopes, tenant scoping, row limit
  test_retention_api.py  admin retention dry-run/delete and audit
  test_ratelimit_api.py  429, Redis fail-closed
  test_demo.py           offline demo end-to-end
  test_postgres.py       PostgreSQL round-trip (marked integration)
```

"Integration" in these paths means FastAPI TestClient + SQLite by default. Only
the PostgreSQL file is marked `integration`; it is excluded from the default run.

## Feature coverage checklist

The suite covers:

- duplicate event delivery (first `201`, retry `200`, no double count);
- duplicate within a batch;
- atomic failure/rollback;
- tenant-scoped ingest and cross-tenant duplicate conflict;
- read/admin tenant isolation for events and aggregations;
- missing API keys, malformed keys, unknown IDs, expiry, revocation;
- ingest/read/admin scope separation and key administration;
- failed/cancelled/partial events with known/missing usage;
- successful-only token totals and NULL-preserving unknown sums;
- coverage counts and formulas;
- daily/monthly/model/api-key/customer groupings, status/model filters;
- pagination and max page enforcement;
- half-open time windows and invalid ranges;
- prompt/completion/credential denylist at top level and nested metadata;
- configurable denylist;
- unknown fields, invalid JSON, oversized body, invalid metadata;
- duration mismatch warning;
- CSV stable header, JSON envelope, tenant-scoped exports, export row limit;
- retention dry run, bounded deletion, audit/key preservation, admin scope;
- rate limiting, retry headers, Redis fail-closed;
- health, readiness, metrics, database unavailable, missing migrations;
- Alembic upgrade on SQLite and schema/index inspection;
- CLI migration, validation, one-time key printing, hash storage, export;
- offline demo totals, duplicate suppression, and artifacts.

## Running subsets

```bash
# one file
uv run pytest tests/unit/test_schemas.py -q

# one test
uv run pytest tests/integration/test_ingest.py::test_single_event_is_idempotent -q

# verbose tracebacks
uv run pytest -m "not integration" -q --tb=long

# stop early
uv run pytest -m "not integration" -q -x
```

## PostgreSQL integration

Requirements:

- PostgreSQL accessible via `DATABASE_URL`;
- a **disposable** database (the test applies migrations and inserts data);
- network access to that database.

```bash
export DATABASE_URL='postgresql://meter:password@127.0.0.1:5432/meter_test'
uv run pytest -m integration -q
```

The test:

1. runs all migrations;
2. verifies the Alembic head;
3. creates a unique tenant and ingest/read keys;
4. posts an event and a duplicate;
5. checks totals, daily grouping, and JSON export;
6. deletes its own rows in a cleanup block.

It is skipped unless `DATABASE_URL` is set and starts with a PostgreSQL scheme.
No testcontainers dependency is required. CI uses a PostgreSQL 16 service.

## CI

`.github/workflows/ci.yml`:

- lint, mypy, config validation, default tests, demo, and package build;
- Python 3.11/3.12/3.13 matrix running the default suite;
- a PostgreSQL 16 integration job;
- a Docker build with no push.

CI uses `uv sync --locked --extra dev`, so `uv.lock` must be committed and current.

## Test design rules

- Use synthetic token counts and fake identifiers. Never use real prompts or
  customer data.
- Do not weaken tenant-isolation or auth assertions to make a test pass.
- Create a fresh SQLite database per test through fixtures; run real migrations,
  not `create_all`, for API tests.
- Keep tests independent; do not rely on execution order.
- Tests that require an external service must be marked `integration` and skip
  cleanly without it.
- Hardware tests, if ever added, must be marked `gpu`, document prerequisites, and
  never be required for basic contribution.
- When adding a failure mode, add a test for the specific error envelope code and
  ensure no sensitive input appears in the response or logs.

## Performance and resource expectations

The default suite is intentionally small and should complete in seconds. The
demo creates several Argon2 hashes and runs a full TestClient flow; it is still
offline and deterministic apart from timestamps/IDs. Do not introduce sleeps,
network calls, or fixed ports into default tests.