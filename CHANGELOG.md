# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `GET /v1/usage/keys` for per-API-key usage aggregation with the shared
  time-range, tenant, model, status, and pagination controls; returns request and
  outcome counts, known successful-token sums, and usage coverage per key.

### Tests

- Regression coverage for cross-tenant `event_id` conflicts in non-atomic and
  atomic batch ingestion, including rollback of valid siblings in atomic mode.

### Fixed

- `usage-metering retention` rejects zero, negative, or oversized `--days` and
  `--batch-size` overrides instead of silently falling back to configured
  defaults, matching the admin API bounds of 1–3650 days and 1–10,000 rows.

## [0.1.0] - 2026-11-28

### Added

- FastAPI service and `usage-metering` CLI for idempotent, multi-tenant
  inference usage accounting.
- Endpoints for single and batch event ingestion, tenant-scoped event lookup,
  totals, daily/monthly/model/customer aggregations, and streaming CSV/JSON
  exports.
- Argon2id API keys with `ingest`, `read`, and `admin` scopes, expiration,
  revocation, last-used tracking, and audit records.
- Strict event validation with RFC 3339 timestamps, tenant IDs in the collection
  form `tenant_<3-63 character slug>`, duration consistency warnings,
  token/usage-status rules, metadata size limits, unknown-field rejection, and a
  recursive prompt/completion/credential denylist.
- SQLAlchemy 2.x persistence for PostgreSQL and SQLite with packaged Alembic
  migration `0001_initial` and fail-closed schema verification at startup.
- UTC half-open aggregation rules: requests by status, successful-token sums
  (excluding failed/cancelled/partial), NULL-preserving unknown usage, duration
  statistics, and `usage_coverage`.
- Bounded retention with batched deletes, dry runs, admin API and CLI commands;
  API-key/audit records are retained.
- Structured JSON logging, request IDs, Prometheus metrics, health/readiness
  checks, body-size limits, configurable in-memory/Redis rate limiting, and
  graceful SIGTERM/SIGINT shutdown.
- Offline SQLite demo with migrations, tenant/API-key setup, synthetic events,
  duplicate handling, reports, exports, and no external services.
- Dockerfile, production-like Compose files, example configuration and event
  payloads, CI matrix for Python 3.11/3.12/3.13, and full documentation.

### Security

- No prompts, completions, request bodies, raw authorization headers, or
  plaintext API keys are stored or logged.
- Tenant isolation is enforced at the API and query layers.
- Unknown key IDs perform a dummy Argon2 verification to reduce timing-based
  enumeration signals.

### Known limitations

- No billing, pricing, invoicing, or payment processing.
- No reconstruction or estimation of missing token usage.
- SQLite is for development and single-writer use; PostgreSQL is required for
  production concurrency.
- The in-memory rate limiter is per-process; use the optional Redis backend for
  shared limits.
- API keys can be created and revoked but not rotated in place.