# Architecture

## Purpose and boundaries

`inference-usage-metering` is a standalone accounting boundary. It receives
sanitised usage events and stores counts, timestamps, statuses, identifiers, and
small operational metadata. It deliberately has no path for prompts,
completions, messages, raw request/response bodies, or credentials.

It is not a gateway, model runtime, billing system, or security-service
replacement. A gateway or runtime must map its upstream usage object into the
event schema and must never forward content.

## Deployment shape

```text
gateway / runtime / custom hook
        │  HTTPS + ingest API key
        ▼
load balancer / TLS proxy
        │
        ▼
┌──────────────────────────────────────────────┐
│ inference-usage-metering (FastAPI)           │
│                                              │
│ request context → auth → rate limit → route  │
│        │                                     │
│        ├── schema validation + denylist      │
│        ├── tenant / attribution resolution   │
│        ├── idempotent PostgreSQL write       │
│        └── query / streaming export          │
└───────────────┬──────────────────────────────┘
                │
       ┌────────┴─────────┐
       ▼                  ▼
  PostgreSQL          optional Redis
  (authoritative)     (rate-limit counters only)
```

SQLite replaces PostgreSQL for local development, tests, and the demo. It is
not recommended for concurrent production writers.

## Process and request lifecycle

1. **ASGI request context** — assigns or validates `X-Request-ID`
   (`req_<32 hex>`), creates context variables, starts timing, and will log one
   bounded access entry. Response headers always include `X-Request-ID`.
2. **Body limit** — rejects `Content-Length` or streamed bodies above
   `server.max_body_bytes` with `413 request_too_large`, before route handling.
3. **Metrics middleware** — records in-flight, status, and latency with route
   templates rather than raw URLs.
4. **Authentication dependency** — extracts `Authorization: Bearer` or
   `X-API-Key`; parses the public key ID; looks up the row; verifies Argon2id;
   checks revocation and expiry; records last use at a bounded interval; sets the
   tenant context and authenticated principal.
5. **Scope + rate limit dependency** — enforces `ingest`, `read`, or `admin`
   (admin implies all) and checks a per-key one-minute limit. Rejections return
   `429` with `Retry-After` and `X-RateLimit-*` headers.
6. **Route handler** — validates the body against the strict event schema,
   resolves tenant/API-key attribution, and performs the database operation in a
   sync worker thread. FastAPI's async layer is not blocked by SQLAlchemy.
7. **Database transaction** — single events use one transaction and
   `INSERT ... ON CONFLICT (event_id) DO NOTHING`. Batch mode uses one transaction
   with per-row conflict handling; atomic mode rolls back on any invalid or
   conflicting item.
8. **Response** — JSON error envelope on failure; direct JSON on success; CSV or
   JSON streamed for exports. Body content is never logged.

## Components

| Module | Responsibility |
|---|---|
| `app.py` | App factory, lifespan, exception handlers, health/readiness/metrics |
| `middleware.py` | Request IDs/logs, body limit, HTTP metrics |
| `deps.py` | Settings and session dependencies |
| `auth.py` | Credential extraction, Argon2 verification, scope dependencies |
| `ratelimit.py` | Sliding-window memory limiter, Redis limiter, resilient fallback |
| `schemas.py` | Pydantic event schema, token rules, denylist, metadata limits |
| `ingest.py` | Attribution resolution, idempotent inserts, batch orchestration |
| `security.py` | Key generation, hashing, revocation, audit records |
| `aggregations.py` | Filter resolution, totals, UTC grouping, coverage |
| `serialization.py` | Stable event and export representations |
| `exports.py` | Streaming CSV/JSON and row-count enforcement |
| `retention.py` | Batched deletion and dry-run counts |
| `config.py` | YAML/env loading, interpolation, strict validation, redaction |
| `logging_setup.py` | JSON Lines/text formatters and request context variables |
| `metrics.py` | Prometheus collector definitions |
| `cli.py` | `usage-metering` commands |
| `demo.py` | Offline SQLite demonstration |
| `migrations/` | Packaging Alembic environment and revision `0001_initial` |

## Persistence

- SQLAlchemy 2.x declarative models with typed mappings.
- `usage_events.event_id` is the global primary key.
- Indexes support `(tenant_id, started_at)`, `(model, started_at)`,
  `(api_key_id, started_at)`, `(status, started_at)`, and global retention by
  `started_at`.
- `api_keys` stores only key metadata and an Argon2id hash. There is no plaintext
  key or reversible encryption.
- `audit_events` records key creation/revocation and retention runs. Retention
  never deletes these records.
- JSON `metadata` is stored under a column named `metadata`, mapped to the ORM
  attribute `event_metadata` to avoid colliding with SQLAlchemy metadata.
- Timestamps are stored in UTC. SQLite values are bound as naive UTC and read
  back with UTC attached; PostgreSQL sessions are pinned to UTC.
- SQLite uses a file database with a busy timeout and foreign-key pragmas;
  concurrent writers should use PostgreSQL.

## Authentication and tenant isolation

A key's plaintext is `key_<32 hex>.<secret>`. The public ID permits an indexed
lookup; only a salted Argon2id hash of the complete plaintext is stored. Unknown
IDs trigger a dummy Argon2 verification so that ID existence and malformed
secrets do not have an obvious timing distinction.

Every route resolves an **effective tenant**:

- `admin` keys may omit a tenant (all tenants) or select one.
- `read`/`ingest` keys are pinned to their own tenant.
- Explicitly requesting a different tenant returns `403 tenant_mismatch`.
- Event retrieval applies the same filter and returns `404` for another tenant.
- Aggregation/service functions enforce the filter again; they do not rely on
  route validation alone.

In production, identifier formats keep tenant IDs globally consistent across the
collection:

```text
tenant_<lowercase slug>
key_<32 lowercase hex>
evt_<32 lowercase hex>
req_<32 lowercase hex>
```

## Idempotency and transactions

`event_id` is chosen by the producer and reused on retries. Inserts use
`ON CONFLICT (event_id) DO NOTHING`; a zero row count means the event already
exists. The existing tenant is checked:

- same tenant → `duplicate: true`, original payload retained;
- different tenant → `409 event_id_conflict` (or a per-item error in a batch).

A producer should never reuse an event ID for a materially different request.
Payload differences are not compared because that would require storing content
or hashing raw bodies; the first accepted record wins.

Batch atomic mode validates and resolves everything first. If any item fails,
the transaction is rolled back and the API returns `422 atomic_batch_failed`.
Non-atomic mode commits valid items, reports invalid items, and returns `207`
when any item errored.

## Aggregation

Aggregations are computed in SQL over `started_at` with half-open UTC windows
`[start, end)`:

- request counts by status;
- successful-only token sums;
- duration sum/average over known values;
- available/partial/unavailable usage counts;
- `usage_coverage = available_usage_events / requests`;
- optional day/month buckets and tenant/model/api-key/status dimensions.

SUM over no known values returns `NULL`. This is intentional; counting unknown
usage as zero would corrupt accounting. See [aggregations.md](aggregations.md).

## Exports

Exports are event-level streams. CSV has a fixed header; JSON is
`{"data":[...],"meta":{...}}`. Metadata is excluded. The row count is checked
before the response starts, so an oversized export fails with `422` rather than
truncating silently. Export streaming uses a dedicated session and `yield_per`
to bound memory. The count and stream are not a single snapshot; concurrent
inserts are read-committed and may appear during streaming.

## Retention

Retention selects IDs older than the cutoff (event `started_at`), deletes them in
bounded batches, and commits each batch. It never deletes `api_keys` or
`audit_events`. Dry-run returns a count without deleting. See
[retention.md](retention.md).

## Logging, metrics, and observability

- JSON Lines to stdout by default. Required fields: timestamp, level, service,
  version, message. Context fields are bounded and allowlisted by the formatter.
- Requests are logged with method, route template, status, duration, and request
  ID. The logger does not include query strings, bodies, prompts, completions,
  tokens, or authorization headers.
- Authentication failures log a reason and the public key ID when available.
- Prometheus metrics use the `pai_` prefix and bounded labels. Tenant IDs, keys,
  event IDs, and URLs are not labels.
- `/health` is process liveness. `/ready` checks `SELECT 1` and the Alembic
  revision. `/metrics` renders the default registry.

## Failure behaviour

| Failure | Behaviour |
|---|---|
| Missing/stale migrations | Startup aborts; `/ready` reports error; CLI exits non-zero |
| Database unavailable | API returns `503 database_unavailable`; readiness 503 |
| Invalid event | `422` with non-secret details; batch item error |
| Oversized body | `413` without reading the full body into application memory |
| Expired/revoked/unknown key | `401`; no usage mutation |
| Insufficient scope / wrong tenant | `403` |
| Rate limit | `429` with bounded retry hint |
| Redis unavailable, fail closed | `503`; auth remains database-authoritative |
| Export too large | `422` before streaming |
| Unexpected error | Generic `500`; only the exception type is logged |

## Scaling notes

The service is stateless apart from the database and optional Redis rate-limit
counters. Multiple replicas can run behind a load balancer; PostgreSQL is the
shared source of truth. In-memory rate limits are per process, so use Redis when
limits must be shared. Retention should run on exactly one scheduler or with an
idempotent leader lock outside the service. Exports and retention can both be
I/O-intensive; schedule them away from peak traffic.

## Explicit non-goals

- Storing prompts, completions, or request bodies.
- Estimating or synthesising missing token usage.
- Billing, pricing, invoicing, or payment processing.
- Providing physical tenant isolation; this is logical application/database
  isolation.
- Replacing a secrets manager, TLS terminator, or full SIEM.