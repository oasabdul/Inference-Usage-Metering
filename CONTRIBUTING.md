Contributing to inference-usage-metering
========================================

Thanks for improving private AI infrastructure tooling. This repository is
independently adoptable and follows the shared conventions in the parent
collection. Participation is covered by our
[Code of Conduct](CODE_OF_CONDUCT.md); report concerns to
[@oasabdul](https://github.com/oasabdul) via GitHub.

## Development setup

Requirements: Python 3.11+, `uv`, and optionally Docker and PostgreSQL for
integration work.

```bash
uv venv
uv pip install -e '.[dev]'
uv run usage-metering validate --config examples/config.yaml
make test
```

`make test` runs `pytest -m "not integration and not gpu"`. Default tests must
never require PostgreSQL, Redis, Docker, a GPU, or network access.

Optional pre-commit hooks run Ruff lint and formatting on staged files before
each commit:

```bash
uvx pre-commit install
uvx pre-commit run
```

The hooks do not replace the full check suite below; Ruff and mypy still need to
pass in CI. Formatting is not yet enforced repository-wide, so avoid mixing a
whole-repository reformat with a behavioural change.

## Before opening a pull request

1. Run `uv run ruff check .` and `uv run mypy src`.
2. Run `uv run pytest -m "not integration and not gpu" -q`.
3. Run `uv run usage-metering demo` and confirm it succeeds offline.
4. Update `CHANGELOG.md`, docs, and tests for behaviour changes.
5. Check that no prompt, completion, API key, token, or real customer data is
   present in code, tests, logs, examples, or screenshots.

For PostgreSQL changes, also run against a **disposable** database:

```bash
DATABASE_URL='postgresql://meter:password@127.0.0.1:5432/meter_test' \
  uv run pytest -m integration -q
```

Never point integration tests at a shared or production database.

## Coding standards

- Python 3.11+, type annotations on all public functions.
- Ruff with the configured rules; line length 110.
- SQLAlchemy 2.x typed ORM style. Synchronous sessions are used deliberately;
  the API routes are sync handlers so database work runs in the thread pool.
- FastAPI dependencies are the authorization and tenant-scoping boundary.
  Enforce tenant filters in the query service as well, never only in the route.
- Structured logs must use `extra={...}` with bounded fields. Do not log request
  bodies, prompts, completions, raw authorization headers, or plaintext keys.
- All timestamps are aware UTC. Always use half-open time windows.
- Missing token usage stays `NULL`. Never convert unknown usage to zero.
- Do not add columns or endpoints that accept content. The content denylist is
  defence in depth, not permission to send content.

## Database migrations

The packaged migration is `src/inference_usage_metering/migrations/versions/0001_initial.py`.
For a new schema change:

1. Add a new Alembic revision; never edit an applied revision.
2. Use a revision ID such as `0002_add_example`.
3. Test `run_migrations()` on a fresh SQLite file and, when available,
   PostgreSQL.
4. Ensure `verify_schema()` still fails closed on an out-of-date database.
5. Update `docs/data-model.md` and the CHANGELOG.

The application never calls `create_all()` and never auto-migrates on startup.
Operators run `usage-metering migrate`; the service refuses to serve otherwise.

## Tests

- Unit tests: pure validation, hashing, rate limiting, aggregation rules,
  retention, CLI config and key lifecycle.
- Integration-style default tests: FastAPI `TestClient` with SQLite and real
  migrations.
- PostgreSQL tests: `tests/integration/test_postgres.py`, marked `integration`.
- Hardware tests: none; `tests/gpu/` is reserved for future non-required cases
  and must document prerequisites.

Use synthetic token counts in tests. Do not fabricate "measured" values in
documentation or reports.

## Security

Please report vulnerabilities privately as described in `SECURITY.md`; do not
open a public issue with exploit details. Do not commit credentials. `.env` and
database files are ignored. Example keys and passwords are placeholders.

## Commits and releases

- Branch: `main`.
- Keep commits focused. Never commit generated database files, `.venv`, or
  build artefacts.
- Versions follow SemVer, use `VERSION`, `pyproject.toml`, and `CHANGELOG.md`,
  and tag releases `v<version>`.
- Container image convention: `ghcr.io/oasabdul/inference-usage-metering:<version>`.
- Contributions are accepted under Apache-2.0 (inbound = outbound).