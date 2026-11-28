# Data Model

## Principles

- Accounting data is append-only for usage events (except retention deletion).
- API-key records are immutable except for `last_used_at` and `revoked_at`.
- Audit records are append-only and never removed by retention.
- No table has a prompt, completion, message, request-body, raw-response, or
  plaintext-key column.
- Timestamps are UTC. SQLite stores bound-naive UTC and attaches UTC on read;
  PostgreSQL uses `timestamptz` with UTC sessions.
- Missing token values are `NULL`, never zero-filled.

## Tables

### `usage_events`

One row per accepted event. `event_id` is the primary key and idempotency key.

| Column | Type | Null | Notes |
|---|---|---|---|
| `event_id` | varchar(36) | no | PK; `evt_<32 hex>` |
| `request_id` | varchar(36) | yes | `req_<32 hex>` |
| `tenant_id` | varchar(70) | no | Tenant accounting boundary |
| `api_key_id` | varchar(36) | no | Attribution key; resolved/validated |
| `model` | varchar(200) | no | Runtime alias |
| `input_tokens` | integer | yes | Non-negative when present |
| `output_tokens` | integer | yes | Non-negative when present |
| `total_tokens` | integer | yes | Non-negative when present |
| `started_at` | timestamptz | no | Aggregation window dimension |
| `completed_at` | timestamptz | no | `>= started_at` |
| `duration_ms` | integer | yes | Non-negative when present |
| `status` | varchar(16) | no | `success`, `failed`, `cancelled`, `partial` |
| `runtime` | varchar(64) | yes | e.g. `vllm`, `sglang`, `triton` |
| `gpu_node` | varchar(128) | yes | Stable node identifier |
| `usage_status` | varchar(16) | no | `available`, `unavailable`, `partial` |
| `metadata` | json | no | Operational metadata, ≤4 KiB default |
| `received_at` | timestamptz | no | Server receipt time |

The ORM attribute is `event_metadata` because `metadata` is reserved by
SQLAlchemy's declarative base.

Check constraints:

- `status IN ('success','failed','cancelled','partial')`
- `usage_status IN ('available','unavailable','partial')`
- `input_tokens IS NULL OR input_tokens >= 0`
- `output_tokens IS NULL OR output_tokens >= 0`
- `total_tokens IS NULL OR total_tokens >= 0`
- `duration_ms IS NULL OR duration_ms >= 0`
- `completed_at >= started_at`

Indexes:

| Index | Columns | Purpose |
|---|---|---|
| primary key | `event_id` | Idempotency, direct lookup |
| `ix_usage_events_tenant_started` | `tenant_id, started_at` | Tenant reports |
| `ix_usage_events_model_started` | `model, started_at` | Model reports |
| `ix_usage_events_api_key_started` | `api_key_id, started_at` | Attribution reports |
| `ix_usage_events_started_at` | `started_at` | Retention and cross-tenant windows |
| `ix_usage_events_status_started` | `status, started_at` | Status-filtered reports |

Tenant isolation does not rely on a foreign key. The application validates tenant
IDs and every read adds a tenant predicate for non-admin principals. A database
FK would require a tenants table that this service does not own.

### `api_keys`

| Column | Type | Null | Notes |
|---|---|---|---|
| `key_id` | varchar(36) | no | PK; public record ID |
| `tenant_id` | varchar(70) | no | Key's only allowed tenant |
| `scope` | varchar(16) | no | `ingest`, `read`, `admin` |
| `key_hash` | text | no | Argon2id encoded hash |
| `label` | varchar(128) | yes | Non-secret label |
| `created_at` | timestamptz | no | Creation time |
| `expires_at` | timestamptz | yes | Expiry; checked on every request |
| `revoked_at` | timestamptz | yes | Revocation; checked after hash verification |
| `last_used_at` | timestamptz | yes | Bounded-interval update |

Constraints/indexes:

- `scope IN ('ingest','read','admin')`
- `ix_api_keys_tenant_id`
- `ix_api_keys_created_at`

There is no plaintext key column, no encryption key, and no recovery path. The
full plaintext is `key_<32 hex>.<url-safe secret>`; the hash covers the full
string. Lookup uses the public ID. Unknown IDs still pay a dummy Argon2 cost.

### `audit_events`

| Column | Type | Null | Notes |
|---|---|---|---|
| `audit_id` | varchar(36) | no | PK; `aud_<32 hex>` |
| `tenant_id` | varchar(70) | yes | Subject tenant when applicable |
| `actor_key_id` | varchar(36) | yes | Admin key ID or null for CLI |
| `action` | varchar(64) | no | `key.created`, `key.revoked`, `retention.ran` |
| `subject_key_id` | varchar(36) | yes | Key affected by key actions |
| `detail` | json | no | Non-secret action detail |
| `created_at` | timestamptz | no | UTC |

Indexes: `ix_audit_events_created_at`, `ix_audit_events_tenant_id`.

Audit detail never contains plaintext keys, hashes, prompts, completions, or
request bodies. Retention currently leaves audit records in place indefinitely;
operators should define their own audit retention and archival policy.

## Relationships

```text
api_keys.key_id  ◄──── usage_events.api_key_id   (logical attribution, no FK)
api_keys.key_id  ◄──── audit_events.subject_key_id (logical, no FK)
tenant_id        ───── usage_events / api_keys / audit_events (logical boundary)
```

No cascading deletes exist. Retention deletes usage events only.

## Migration

The packaged Alembic revision is `0001_initial`. It creates all three tables,
checks, and indexes. The application never calls `create_all()`.

- `usage-metering migrate --config CONFIG` applies revisions.
- Startup verifies the DB revision equals packaged head; mismatch aborts.
- `GET /ready` rechecks revision and database connectivity.
- Tests apply the real migration to fresh SQLite files; the optional PostgreSQL
  integration test applies it to a disposable database.

Future revisions must be additive/compatible or accompanied by an explicit
upgrade window. Never edit an applied revision.

## SQLite considerations

- Enabled by default for local development and the demo.
- Single-writer concurrency and limited `ALTER TABLE` support; Alembic is
  configured with batch rendering for future SQLite migrations.
- JSON is stored as SQLite JSON text and returned through SQLAlchemy.
- Timezone-aware values are normalised manually because SQLite lacks
  `timestamptz`.
- Do not run multiple production writers against a SQLite file on network
  storage.
- Retention deletes do not necessarily shrink the file; use `VACUUM` during
  maintenance if disk reclamation matters, with appropriate locking.

## PostgreSQL considerations

- `timestamptz` with sessions pinned to UTC via libpq options.
- JSON uses SQLAlchemy's generic JSON type (portable); no JSONB-specific indexes
  are required by this version.
- Indexes are ordinary B-tree indexes; monitor size and bloat.
- Use a connection pool sized for workers and database limits.
- Schema migrations use transactional DDL in normal PostgreSQL operation.

## Capacity and cardinality

The schema is intentionally narrow. Row size is dominated by identifiers,
metadata, and JSON overhead. Metadata is capped at 4 KiB by default. Metrics do
not label by tenant/event/key, keeping Prometheus cardinality bounded. Aggregation
query cost scales with events in the selected window; indexes cover the primary
filters. Exports and retention are intentionally batched/streamed.

There is no partitioning in 0.1.0. At large volumes, partition `usage_events` by
month in PostgreSQL or archive/export before retention; that is an operational
extension, not an automatic feature.