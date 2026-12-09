# inference-usage-metering

Idempotent, multi-tenant usage accounting for private inference services. It ingests token-count and request-outcome events from gateways, runtimes, or custom instrumentation, stores accounting records in SQLite or PostgreSQL, and exposes tenant-scoped query, aggregation, and export APIs.

**It never stores or logs prompts, completions, request bodies, or API keys.** Token values are never invented: missing upstream usage is stored as `NULL`, excluded from token totals, and reported through coverage fields.

- Python `>=3.11`
- Package `inference_usage_metering`
- CLI `usage-metering`
- Version `0.1.0`
- Licence Apache-2.0

## Overview

Metering sits beside an inference gateway. The gateway authenticates customer requests, calls a model, and emits one usage event per completed request. Events are keyed by `event_id`, so retries are safe and never double-count.

The service is useful on its own. It does not require the other repositories in the private AI infrastructure collection, PostgreSQL, Redis, Docker, or a GPU.

## Features

- **Idempotent ingestion** — `event_id` is a primary key; duplicate deliveries return `200` with `duplicate: true`, while first delivery returns `201`.
- **Batch ingestion** — up to 500 events by default, with per-event results. Atomic mode rejects the whole batch on one invalid event.
- **Tenant-scoped auth** — Argon2id-hashed API keys with `ingest`, `read`, and `admin` scopes. Tenant filters are enforced in the query layer.
- **Accounting-safe aggregation** — daily, monthly, model, API-key, customer, and custom groupings in UTC with half-open intervals. Failed, cancelled, and partial events are counted as requests but excluded from successful-token totals.
- **Missing usage is visible** — token fields stay `NULL`; aggregate sums return `NULL` when no known values exist; `usage_coverage` reports known-usage coverage.
- **JSON and CSV exports** — stable CSV header, JSON `data`/`meta` envelope, `Content-Disposition`, row-count limits, and streaming responses.
- **Retention** — bounded batched deletion of old usage events; API-key and audit records are retained.
- **Schema validation and content denial** — strict event schema, RFC 3339 timestamps, duration checks, metadata size limits, and a recursive denylist that rejects prompt/completion-like fields.
- **Operable service** — structured JSON logs, Prometheus metrics, health/readiness checks, request IDs, body limits, rate limiting, graceful shutdown, Alembic migrations, and fail-closed schema checks.
- **SQLite demo** — `usage-metering demo` exercises the full HTTP API without PostgreSQL, Redis, Docker, or a GPU.

## Architecture

```text
gateway / runtime / custom instrumentation
        │  POST /v1/events or /v1/events/batch
        ▼
FastAPI request context → authentication → rate limit → schema validation
        │
        ├── tenant + attribution resolution
        ├── INSERT ... ON CONFLICT (event_id) DO NOTHING
        ▼
SQLAlchemy 2.x ── SQLite (local/tests) or PostgreSQL (production)
        │
        ├── UTC aggregation queries
        ├── streaming exports
        └── bounded retention
        │
        ├── JSON logs to stdout
        └── Prometheus /metrics
```

Core components:

| Component | Responsibility |
|---|---|
| `api.py` | Versioned HTTP routes |
| `schemas.py` | Event validation and recursive content denylist |
| `ingest.py` | Tenant/key resolution, idempotent insert, batch semantics |
| `security.py` | Argon2id key generation, verification, revocation, audit |
| `aggregations.py` | Status counts, successful-token sums, coverage, UTC grouping |
| `exports.py` | Streaming CSV/JSON exports |
| `retention.py` | Batched deletion of old usage events |
| `middleware.py` | Request IDs, structured access logs, body limit, metrics |
| `migrations/` | Packaged Alembic revision `0001_initial` |

## Required endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/events` | Ingest one event |
| `POST` | `/v1/events/batch` | Ingest up to the configured maximum |
| `GET` | `/v1/events/{event_id}` | Retrieve an event (tenant-scoped) |
| `GET` | `/v1/usage` | Totals and optional time/dimension series |
| `GET` | `/v1/usage/daily` | Daily aggregation |
| `GET` | `/v1/usage/monthly` | Monthly aggregation |
| `GET` | `/v1/usage/models` | Usage grouped by model |
| `GET` | `/v1/usage/keys` | Usage grouped by API key |
| `GET` | `/v1/usage/customers` | Usage grouped by tenant |
| `GET` | `/v1/usage/export?format=csv\|json` | Streaming export |
| `GET` | `/health` | Liveness |
| `GET` | `/ready` | Database and migration readiness |
| `GET` | `/metrics` | Prometheus text exposition |

Administrative routes: `GET/POST /v1/keys`, `DELETE /v1/keys/{key_id}`, `POST /v1/admin/retention/run`. They require the `admin` scope.

## Quick start

```bash
cd inference-usage-metering
uv venv
uv pip install -e '.[dev]'

uv run usage-metering validate --config examples/config.yaml
uv run usage-metering migrate --config examples/config.yaml
uv run usage-metering create-key --config examples/config.yaml \
  --tenant tenant_acme --scope ingest
uv run usage-metering serve --config examples/config.yaml
```

In another terminal, use the key printed by `create-key` exactly once:

```bash
export METERING_KEY='key_...'   # paste the printed key
curl -sS -X POST http://127.0.0.1:8081/v1/events \
  -H "Authorization: Bearer $METERING_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "event_id": "evt_0123456789abcdef0123456789abcdef",
    "request_id": "req_0123456789abcdef0123456789abcdef",
    "tenant_id": "tenant_acme",
    "model": "chat",
    "input_tokens": 128,
    "output_tokens": 256,
    "total_tokens": 384,
    "started_at": "2026-11-28T10:00:00Z",
    "completed_at": "2026-11-28T10:00:02Z",
    "duration_ms": 2000,
    "status": "success",
    "runtime": "vllm",
    "gpu_node": "gpu-01",
    "usage_status": "available",
    "metadata": {}
  }'
```

The token values above illustrate the payload shape; they are not measurements. Never send prompts or completions.

```bash
uv run usage-metering create-key --config examples/config.yaml \
  --tenant tenant_acme --scope read
uv run usage-metering demo --output /tmp/usage-metering-demo
```

`demo` runs migrations on a temporary SQLite database, creates tenant keys, starts the ASGI app with `TestClient`, ingests synthetic events (including a duplicate and failed/cancelled/partial outcomes), prints daily/model/customer reports, and writes JSON/CSV exports. It needs no external services.

## Installation

From source with uv (recommended):

```bash
uv venv
uv pip install -e '.[dev]'
```

Production installation with pip:

```bash
python -m venv .venv
. .venv/bin/activate
pip install .
usage-metering migrate --config /etc/inference-usage-metering/config.yaml
```

Optional Redis rate-limit backend:

```bash
pip install 'inference-usage-metering[redis]'
```

PostgreSQL is supported through `psycopg` (installed by default). SQLite is supported for development, tests, and the demo. See [docs/installation.md](docs/installation.md).

## Configuration

Human-authored configuration is YAML with strict unknown-key rejection:

```yaml
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: production
spec:
  database:
    url: ${DATABASE_URL}
  server:
    host: 0.0.0.0
    port: 8081
    max_body_bytes: 1048576
  ingestion:
    max_batch_size: 500
    max_metadata_bytes: 4096
    denied_metadata_keys: []
  retention:
    days: 90
    batch_size: 1000
  rate_limit:
    backend: memory
    ingest_per_minute: 6000
    read_per_minute: 1200
  logging:
    level: info
    format: json
```

Precedence is **CLI flag > environment variable > YAML file > built-in default**. `DATABASE_URL`, `REDIS_URL`, `METERING_HOST`, `METERING_PORT`, `PAI_LOG_LEVEL`, `PAI_LOG_FORMAT`, and `PAI_SERVICE_NAME` are supported. `${VAR}` and `${VAR:-default}` interpolation is available in YAML. Configuration validation never connects to the database:

```bash
usage-metering validate --config examples/config.yaml --json
```

Secrets belong in environment variables or a secret manager, never in committed YAML. Printed configuration redacts URL passwords. See [docs/configuration.md](docs/configuration.md).

## Usage

### Authentication and scopes

API keys have the plaintext form `key_<32 lowercase hex>.<secret>`. Only an Argon2id hash is stored. The key ID is a public record identifier.

| Scope | Permissions |
|---|---|
| `ingest` | Write events for its own tenant |
| `read` | Read its own tenant's events, usage, and exports |
| `admin` | Read/write across tenants, manage keys, run retention |

`tenant_id` and `api_key_id` are resolved from the authenticated principal. A provided event tenant must match the key's tenant unless the key is `admin`. A provided `api_key_id` must exist and belong to the resolved tenant; when omitted, the authenticated key ID is stored. Admin ingestion may target another tenant.

### Idempotency

- First event: `201` with `"duplicate": false`.
- Retry: `200` with `"duplicate": true`; the original row and tokens are unchanged.
- Duplicate `event_id` belonging to a different tenant: `409 event_id_conflict`.
- Batch responses preserve request order and return per-event statuses. Non-atomic HTTP status is `207` when any item fails; atomic mode returns `422 atomic_batch_failed` and commits nothing.
- Late events are accepted; `received_at` records when the service saw them.

### Aggregation rules

- Requests count every stored event.
- `successful`, `failed`, `cancelled`, and `partial` count statuses.
- `input_tokens`, `output_tokens`, and `total_tokens` sum **successful events only**.
- Token sums are `NULL` if no known successful token values exist; they are never coerced to zero.
- `usage_coverage = available_usage_events / requests` in the filtered window.
- Duration sums/averages use events with a non-null `duration_ms`.
- Queries use UTC and half-open `[start, end)` windows. Default window: last 30 days.

Example:

```bash
curl -sS 'http://127.0.0.1:8081/v1/usage?start=2026-11-01T00:00:00Z&end=2026-12-01T00:00:00Z' \
  -H "Authorization: Bearer $READ_KEY"
```

Endpoint-specific parameters and response envelopes are documented in [docs/api.md](docs/api.md) and [docs/aggregations.md](docs/aggregations.md).

### Exports

```bash
curl -sS -D headers.txt 'http://127.0.0.1:8081/v1/usage/export?format=csv' \
  -H "Authorization: Bearer $READ_KEY" -o usage.csv
```

CSV has a stable header and streams event-level rows. JSON is an envelope: `{"data":[...],"meta":{...}}`. Metadata is not exported. The configured maximum row count is enforced before streaming; narrow the time range if the request is rejected.

```bash
usage-metering export --config examples/config.yaml \
  --format json --output usage.json
```

### Retention

Default retention is 90 days. Deletion is based on `started_at`, runs in bounded batches, and removes only `usage_events`. API-key and audit records are retained. Test with a dry run first:

```bash
usage-metering retention --config examples/config.yaml --dry-run
usage-metering retention --config examples/config.yaml --days 30
```

Retention is an operational convenience, not a legal retention policy. Backups, accounting controls, and jurisdictional requirements remain the operator's responsibility.

## Integration

### Gateway

On each completed inference request, emit one event:

```json
{
  "event_id": "evt_4f8c0000000000000000000000000000",
  "request_id": "req_2b1d0000000000000000000000000000",
  "tenant_id": "tenant_acme",
  "api_key_id": "key_9a3c0000000000000000000000000000",
  "model": "chat",
  "input_tokens": 128,
  "output_tokens": 256,
  "total_tokens": 384,
  "started_at": "2026-11-28T10:00:00Z",
  "completed_at": "2026-11-28T10:00:02Z",
  "duration_ms": 2000,
  "status": "success",
  "runtime": "vllm",
  "gpu_node": "gpu-01",
  "usage_status": "available"
}
```

Rules for producers:

- Generate `event_id` once per request and reuse it on retries.
- Do not send prompts, messages, completions, responses, raw inputs/outputs, authorization headers, or API keys.
- Map upstream usage exactly. If usage is absent, send `usage_status: "unavailable"` and null tokens; do not send `0`.
- Keep timestamps RFC 3339 with a UTC offset.
- Use an `ingest` key scoped to the event tenant. If one gateway serves multiple tenants, provision one ingest key per tenant. An admin key can ingest across tenants; when `api_key_id` is omitted, the admin key is recorded as attribution.
- Treat `409 event_id_conflict` as a producer defect; do not retry it endlessly.

### LiteLLM and OpenAI-compatible gateways

LiteLLM (or any proxy) can emit metering events in a post-call hook using the response's usage object. Map `usage.prompt_tokens` → `input_tokens`, `usage.completion_tokens` → `output_tokens`, and `usage.total_tokens` → `total_tokens`. Never forward `messages` or response content. See [docs/integration.md](docs/integration.md) for a Python producer example and retry guidance.

### Prometheus

Scrape `GET /metrics`. Custom metrics use the `pai_` prefix:

- `pai_metering_http_requests_total{method,path,status}`
- `pai_metering_http_request_duration_seconds{method,path}`
- `pai_metering_events_total{result}`
- `pai_metering_batch_events_total{result}`
- `pai_metering_auth_failures_total{reason}`
- `pai_metering_rate_limit_rejections_total{kind}`
- `pai_metering_exports_total{format}`
- `pai_metering_export_rows_total{format}`
- `pai_metering_retention_deleted_events_total`
- `pai_metering_retention_runs_total{mode}`

Labels never contain tenant IDs, event IDs, keys, request IDs, or user input.

## Testing

```bash
uv run ruff check .
uv run mypy src
uv run pytest -m "not integration" -q
uv run usage-metering demo
```

Default tests use only SQLite and FastAPI `TestClient`; they require no PostgreSQL, Redis, Docker, or GPU. PostgreSQL tests are marked `integration` and skip unless `DATABASE_URL` points at a disposable PostgreSQL database:

```bash
DATABASE_URL='postgresql://meter:password@127.0.0.1:5432/meter_test' \
  uv run pytest -m integration -q
```

The suite covers duplicate and batch idempotency, tenant isolation, scopes, expired/revoked keys, failed/cancelled/partial and missing usage, denylist/schema failures, oversized bodies, migrations, pagination, exports, retention, rate limits, CLI key creation/export/migration, and the offline demo. See [docs/testing.md](docs/testing.md).

## Troubleshooting

| Symptom | Check |
|---|---|
| Startup: schema is not migrated | Run `usage-metering migrate --config ...`; verify `DATABASE_URL` points at the intended database |
| `401 missing_api_key` | Send `Authorization: Bearer <key>` or `X-API-Key` |
| `401 invalid_api_key` | Key is unknown or malformed; keys cannot be recovered, create a new one |
| `403 insufficient_scope` | Use a key with the required scope; admin implies all |
| `403 tenant_mismatch` | A tenant key is writing/querying another tenant |
| `422 forbidden_field` | Remove prompt/completion/credential-like keys from event or metadata |
| `413 request_too_large` | Reduce the body; default limit is 1 MiB |
| `429 rate_limited` | Honour `Retry-After`; raise configured limits for legitimate load |
| `503 rate_limit_unavailable` | Redis backend is unavailable while `fail_closed: true` |
| `503 database_unavailable` | Database connectivity, credentials, pool exhaustion |
| SQLite "database is locked" | Use PostgreSQL for concurrent writers; reduce long export/retention overlap |
| Export `422 export_too_large` | Narrow the time range or raise `max_export_rows` |
| Duration warning | `duration_ms` differs from `completed_at - started_at` by more than 5 s; investigate producer |

Full guidance: [docs/troubleshooting.md](docs/troubleshooting.md). Common
questions about idempotency, scopes, exports, and retention are answered in
[docs/faq.md](docs/faq.md).

## Security

- API keys are generated with `secrets` and stored as Argon2id hashes. Plaintext is shown once. Unknown key IDs perform a dummy Argon2 verification.
- Tenant isolation is enforced at both the route and query layers. Admin is the only cross-tenant scope.
- Logs contain request/tenant/key IDs only where needed, never plaintext keys or content. Request bodies are not logged.
- Event and metadata keys are checked against a recursive denylist; Pydantic rejects unknown fields.
- Request bodies are size-limited; rate limiting is bounded and optional Redis-backed.
- Administrative endpoints require `admin`.
- `/health`, `/ready`, `/docs`, and `/metrics` are unauthenticated. Restrict them at the network edge as appropriate.
- Deploy behind TLS. The service does not terminate TLS itself.
- This repository is not billing software, a payment processor, or a substitute for a full security review. See [SECURITY.md](SECURITY.md) and [docs/security.md](docs/security.md).

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/development.md](docs/development.md). Never commit secrets, prompt/completion fixtures, or production data. Run lint, type checks, and the default test suite before opening a pull request. Near-term improvements are listed in [docs/roadmap.md](docs/roadmap.md).

## Licence

Apache License 2.0. See [LICENSE](LICENSE).

## Known limitations

- No billing, invoicing, pricing, or payment integration. It records usage; it does not charge for it.
- Prompts and completions are unsupported by design. There is no reconstruction of missing usage.
- SQLite is for development and single-writer scenarios. Use PostgreSQL for production concurrency.
- The default in-memory rate limiter is per-process. Use the Redis backend when multiple workers/replicas must share limits.
- Redis is a rate-limit counter store only. The database is authoritative for key state.
- Aggregations reflect event timestamps, so late-arriving events change historical reports. Producers should send promptly and idempotently.
- `usage_coverage` reports available usage as a fraction of requests; it does not estimate missing tokens.
- Retention deletes usage events only. Audit events and API-key rows are never removed by retention.
- Exports are read-committed snapshots over a streaming query; concurrent inserts can appear between the row-count check and stream completion.
- API keys are immutable per record (create/revoke); there is no in-place rotation endpoint.
- There is no built-in OpenTelemetry tracing exporter, SSO, or web UI.