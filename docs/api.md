# API Reference

Base path: `/`. All timestamps are RFC 3339 UTC. The service returns `Z`-suffixed
timestamps. Request and response bodies are JSON unless noted; exports are CSV or
JSON.

Interactive OpenAPI is available at `/docs` and `/openapi.json` when
`server.docs_enabled` is true.

## Authentication

Send one of:

```http
Authorization: Bearer key_<32 hex>.<secret>
```

```http
X-API-Key: key_<32 hex>.<secret>
```

`Authorization` takes precedence when both are present. The raw credential is
never logged.

| Scope | Allows |
|---|---|
| `ingest` | `POST /v1/events`, `POST /v1/events/batch` for its tenant |
| `read` | Event lookup, usage queries, exports for its tenant |
| `admin` | All read/ingest operations cross-tenant, key management, retention |

Admin satisfies every scope. A read key cannot ingest; an ingest key cannot read.

## Request controls

- Body limit: `server.max_body_bytes` (default 1,048,576 bytes), enforced for
  declared and chunked bodies. Oversized requests return `413`.
- Rate limits: per key, one-minute window. Responses include
  `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset`.
  Rejections include `Retry-After`.
- Request correlation: clients may send `X-Request-ID: req_<32 hex>`; invalid
  values are replaced. Every response includes `X-Request-ID`.
- Batch limit: `ingestion.max_batch_size` (default 500).
- Page limit: `aggregation.max_page_size` (default 1000).
- Export limit: `aggregation.max_export_rows` (default 100,000).

## Error envelope

```json
{
  "error": {
    "type": "invalid_request_error",
    "code": "forbidden_field",
    "message": "Field '$.metadata.prompt' is not allowed. Prompts, completions, request bodies, and credentials must never be sent to this service.",
    "request_id": "req_0123456789abcdef0123456789abcdef",
    "details": [
      {"loc": "$.metadata.prompt", "msg": "...", "type": "value_error"}
    ]
  }
}
```

`details` is omitted when empty. Validation details never include submitted
values. Error types are `invalid_request_error`, `authentication_error`,
`permission_error`, `not_found_error`, `conflict_error`, `rate_limit_error`,
`service_unavailable`, or `server_error`.

### Common status codes

| Status | Meaning |
|---|---|
| `200` | Success / duplicate ingest |
| `201` | Created (event, batch with creations, API key) |
| `207` | Batch completed with one or more item errors |
| `400` | Malformed JSON |
| `401` | Missing, malformed, unknown, expired, or revoked key |
| `403` | Insufficient scope or tenant mismatch |
| `404` | Event/key not found in the caller's scope |
| `409` | Cross-tenant duplicate `event_id` |
| `413` | Body exceeds configured limit |
| `422` | Validation, batch-size, page-size, export-size, or range failure |
| `429` | Rate limit exceeded |
| `500` | Unhandled error (generic message) |
| `503` | Database unavailable or fail-closed rate-limit backend |

### Error codes

`missing_api_key`, `malformed_api_key`, `invalid_api_key`, `api_key_expired`,
`api_key_revoked`, `insufficient_scope`, `tenant_mismatch`, `forbidden_field`,
`unknown_field`, `invalid_event`, `metadata_too_large`, `metadata_not_json`,
`request_too_large`, `invalid_json`, `validation_error`, `event_id_conflict`,
`empty_batch`, `batch_too_large`, `atomic_batch_failed`, `api_key_not_found`,
`api_key_tenant_mismatch`, `invalid_event_id`,
`invalid_time_range`, `invalid_group_by`, `invalid_status`, `invalid_tenant_id`,
`invalid_model`, `invalid_api_key_id`, `invalid_granularity`, `limit_too_large`,
`invalid_limit`, `invalid_offset`, `rate_limited`, `rate_limit_unavailable`,
`export_too_large`, `event_not_found`, `key_not_found`, `invalid_key_request`,
`database_unavailable`, `internal_error`, `not_found`, `method_not_allowed`.

## Event object

```json
{
  "event_id": "evt_0123456789abcdef0123456789abcdef",
  "request_id": "req_0123456789abcdef0123456789abcdef",
  "tenant_id": "tenant_acme",
  "api_key_id": "key_0123456789abcdef0123456789abcdef",
  "model": "chat",
  "input_tokens": 128,
  "output_tokens": 256,
  "total_tokens": 384,
  "started_at": "2026-11-28T10:00:00.000000Z",
  "completed_at": "2026-11-28T10:00:02.000000Z",
  "duration_ms": 2000,
  "status": "success",
  "runtime": "vllm",
  "gpu_node": "gpu-01",
  "usage_status": "available",
  "metadata": {},
  "received_at": "2026-11-28T10:00:02.123456Z"
}
```

Token values above are an illustrative payload shape, not measurements.

Fields:

| Field | Type / rules |
|---|---|
| `event_id` | `evt_<32 lowercase hex>`, globally unique |
| `request_id` | `req_<32 lowercase hex>` or null |
| `tenant_id` | Resolved tenant, `tenant_<slug>` |
| `api_key_id` | Resolved attribution key ID |
| `model` | 1–200 printable characters; runtime alias |
| `input_tokens` | Non-negative integer or null |
| `output_tokens` | Non-negative integer or null |
| `total_tokens` | Non-negative integer or null |
| `started_at` | RFC 3339 UTC; required |
| `completed_at` | RFC 3339 UTC; required, `>= started_at` |
| `duration_ms` | Non-negative integer or null |
| `status` | `success`, `failed`, `cancelled`, `partial` |
| `runtime` | ≤64 characters or null |
| `gpu_node` | ≤128 characters or null |
| `usage_status` | `available`, `unavailable`, `partial` |
| `metadata` | JSON object, ≤4 KiB canonical JSON, denylisted keys rejected |
| `received_at` | Server receipt timestamp; generated, not client-supplied |

`usage_status=available` requires all token fields; `partial` requires at least
one; `unavailable` requires all null. See [usage.md](usage.md).

## Ingestion

### `POST /v1/events`

Request body: one event object. Unknown fields and denylisted keys are rejected.

- `201 Created` — stored first time:
  ```json
  {"event_id":"evt_...","duplicate":false,"tenant_id":"tenant_acme","warnings":[]}
  ```
- `200 OK` — already present for this tenant:
  ```json
  {"event_id":"evt_...","duplicate":true,"tenant_id":"tenant_acme","warnings":[]}
  ```
- `409 event_id_conflict` — ID exists for a different tenant.
- `422` — schema/content failure.
- `403 tenant_mismatch` — ingest key used for another tenant.
- If `api_key_id` is omitted, the authenticated key ID is stored as attribution.

`warnings` entries are objects like
`{"code":"duration_mismatch","message":"..."}`. Warnings do not reject the event.
`total_tokens_mismatch` is also a warning.

### `POST /v1/events/batch`

```json
{
  "events": [{"event_id": "evt_...", "...": "..."}],
  "atomic": false
}
```

`atomic` defaults to `ingestion.atomic_batch`. Body is at most
`ingestion.max_batch_size` items.

Non-atomic response `207` when any item errors:

```json
{
  "results": [
    {"event_id":"evt_...","status":"created","duplicate":false,"tenant_id":"tenant_acme","warnings":[]},
    {"event_id":"evt_...","status":"duplicate","duplicate":true,"tenant_id":"tenant_acme","warnings":[]},
    {"event_id":"evt_...","status":"error","duplicate":false,"error":{"code":"invalid_event","message":"...","details":[]}}
  ],
  "summary": {"received": 3, "created": 1, "duplicate": 1, "errors": 1},
  "atomic": false
}
```

HTTP status: `201` if at least one created and none errored; `200` if all
duplicates; `207` if any errors. Atomic mode with any validation/conflict error
returns `422 atomic_batch_failed` and commits nothing; the `details` array
contains per-item results.

### `GET /v1/events/{event_id}`

Returns the event object (including metadata). Read or admin scope.

- Invalid ID syntax: `422 invalid_event_id`.
- Not found or another tenant: `404 event_not_found`.
- Ingest scope: `403 insufficient_scope`.

## Usage

All usage endpoints accept these filters:

| Query | Type | Notes |
|---|---|---|
| `tenant_id` | string | Admin may cross tenants; others must omit or use own |
| `model` | string | Exact match |
| `api_key_id` | string | `key_...` |
| `status` | string | `success|failed|cancelled|partial` |
| `start` | RFC 3339 | Inclusive; defaults to `end - 30 days` |
| `end` | RFC 3339 | Exclusive; defaults to now |
| `group_by` | string | Daily/monthly/usage only; comma-separated dimensions |
| `limit` | int | Grouped endpoints; defaults to 100 |
| `offset` | int | Grouped endpoints; default 0 |

`group_by` entries: `tenant_id`, `model`, `api_key_id`, `status`. Order is always
normalized to that order.

There is no upper bound on the query range beyond row/page limits and database
capacity. Use narrower ranges for exports.

### `GET /v1/usage`

Additional query: `granularity=none|day|month` (default `none`).

```json
{
  "totals": {
    "requests": 9,
    "successful": 6,
    "failed": 1,
    "cancelled": 1,
    "partial": 1,
    "input_tokens": 1270,
    "output_tokens": 535,
    "total_tokens": 1805,
    "duration_ms_sum": 11150,
    "duration_ms_avg": 1238.889,
    "usage_coverage": 0.777778,
    "available_usage_events": 7,
    "partial_usage_events": 1,
    "unavailable_usage_events": 1
  },
  "series": [],
  "meta": {
    "start": "2026-11-01T00:00:00.000000Z",
    "end": "2026-12-01T00:00:00.000000Z",
    "tenant_id": "tenant_acme",
    "model": null,
    "api_key_id": null,
    "status": null,
    "granularity": "none",
    "group_by": [],
    "token_accounting": "...",
    "usage_coverage_definition": "...",
    "limit": 100,
    "offset": 0,
    "has_more": false
  }
}
```

`series` is empty unless `granularity` or `group_by` is used. Series rows contain
`date` or `month` plus requested dimensions and the same metric fields. Example:

```json
{"date":"2026-11-27","model":"chat","requests":4,"successful":3,"total_tokens":785}
```

The metric counts above are illustrative.

### `GET /v1/usage/daily`

Returns `{"data":[rows],"meta":{...}}`. Each row has `date` (`YYYY-MM-DD`), any
`group_by` dimensions, and metric fields. Accepts all shared filters and
pagination. Default window 30 days.

### `GET /v1/usage/monthly`

Same as daily with `month` (`YYYY-MM`).

### `GET /v1/usage/models`

Returns `{"data":[{"model":"chat", ...metrics}],"meta":{...,"grouped_by":["model"]}}`.
Admin sees all visible tenants combined unless it filters by tenant. Read keys are
tenant-scoped.

### `GET /v1/usage/keys`

Returns `{"data":[{"api_key_id":"key_...", ...metrics}],"meta":{...,"grouped_by":["api_key_id"]}}`.
One row per attribution key with matching usage events, ordered by `api_key_id`
ascending. Accepts all shared filters and pagination. Read keys see only keys that
appeared in their own tenant's events; admin sees all visible tenants combined
unless it filters by tenant. Keys with no matching events are omitted.

### `GET /v1/usage/customers`

Returns `{"data":[{"tenant_id":"tenant_acme", ...metrics}],"meta":{...,"grouped_by":["tenant_id"]}}`.
Admin sees all tenants; read keys see only their own tenant. Admin-only in the
sense that cross-tenant visibility requires admin, not that read is rejected.

### Metric field definitions

| Field | Definition |
|---|---|
| `requests` | All stored events matching the filters |
| `successful` | `status=success` |
| `failed` | `status=failed` |
| `cancelled` | `status=cancelled` |
| `partial` | `status=partial` |
| `input_tokens` | SUM(input_tokens) over successful events only |
| `output_tokens` | SUM(output_tokens) over successful events only |
| `total_tokens` | SUM(total_tokens) over successful events only |
| `duration_ms_sum` | SUM(duration_ms) over all events with known duration |
| `duration_ms_avg` | AVG(duration_ms) over all events with known duration |
| `available_usage_events` | Count with `usage_status=available` |
| `partial_usage_events` | Count with `usage_status=partial` |
| `unavailable_usage_events` | Count with `usage_status=unavailable` |
| `usage_coverage` | `available_usage_events / requests` (0.0 when empty) |

Token sums are `null` when no successful token values are known. They are never
`0` merely because usage is missing. See [aggregations.md](aggregations.md).

## Exports

### `GET /v1/usage/export?format=csv|json`

Accepts the shared filters except `group_by`, `limit`, and `offset`. Defaults to
the last 30 days. Read or admin scope.

CSV:

- `Content-Type: text/csv; charset=utf-8`
- `Content-Disposition: attachment; filename="usage-export-<timestamp>.csv"`
- `X-Export-Rows: <count>`
- Stable header:
  `event_id,request_id,tenant_id,api_key_id,model,input_tokens,output_tokens,total_tokens,started_at,completed_at,duration_ms,status,runtime,gpu_node,usage_status,received_at`
- Null values render as empty fields.
- Metadata is excluded.

JSON:

- `Content-Type: application/json; charset=utf-8`
- `Content-Disposition: attachment; filename="usage-export-<timestamp>.json"`
- `X-Export-Rows`
- Streaming envelope:

```json
{
  "data": [
    {"event_id": "evt_...", "input_tokens": null, "...": "..."}
  ],
  "meta": {
    "format": "json",
    "count": 1,
    "generated_at": "2026-11-28T10:00:00.000000Z",
    "start": "...",
    "end": "...",
    "tenant_id": "tenant_acme",
    "model": null,
    "api_key_id": null,
    "status": null,
    "metadata_included": false,
    "token_fields": "null means the value is unknown and was not estimated"
  }
}
```

- `422 export_too_large` if count exceeds `aggregation.max_export_rows`.
- Invalid `format` yields a FastAPI validation error (`422 validation_error`).
- Count is a pre-stream check, not an isolation snapshot. Concurrent writes may
  appear in the stream.

## Administration

All key and retention routes require `admin`.

### `GET /v1/keys`

Query: `tenant_id`, `limit`, `offset`. Returns public key records only, never
hashes or plaintext:

```json
{
  "data": [
    {
      "key_id": "key_...",
      "tenant_id": "tenant_acme",
      "scope": "read",
      "label": "reporting",
      "created_at": "...",
      "expires_at": null,
      "revoked_at": null,
      "last_used_at": "..."
    }
  ],
  "meta": {"limit": 100, "offset": 0, "has_more": false, "tenant_id": null}
}
```

### `POST /v1/keys`

```json
{"tenant_id": "tenant_acme", "scope": "read", "label": "reporting", "expires_at": "2027-06-30T23:59:59Z"}
```

`expires_at` must be in the future. Response `201`:

```json
{
  "api_key": "key_<32 hex>.<secret>",
  "key": {"key_id": "key_...", "tenant_id": "tenant_acme", "scope": "read", "...": "..."},
  "warning": "This API key is shown only once. Store it in a secret manager now; the server stores only its Argon2id hash."
}
```

The plaintext appears only in this response. Audit records store the key ID, not
the key.

### `DELETE /v1/keys/{key_id}`

Revokes a key. Idempotent; already-revoked keys return `revoked_now: false`.
Response `200`:

```json
{"key": {"key_id": "key_...", "revoked_at": "...", "...": "..."}, "revoked_now": true}
```

Unknown key: `404 key_not_found`. Revocation takes effect for subsequent requests.
An admin may revoke its own key; the current request still completes.

## Retention

### `POST /v1/admin/retention/run`

Body (all optional):

```json
{"days": 30, "batch_size": 1000, "dry_run": false}
```

Defaults come from `spec.retention`. Returns:

```json
{
  "cutoff": "2026-10-29T10:00:00.000000Z",
  "days": 30,
  "deleted": 1200,
  "would_delete": 0,
  "dry_run": false,
  "batches": 2,
  "note": "Only usage events are deleted. API-key and audit records are retained. Confirm backup, accounting, and legal obligations before production use."
}
```

A dry run returns `would_delete` and zero `deleted`. `days`/`batch_size` must be
positive. Audit records are written for both dry and real runs. See
[retention.md](retention.md).

## System endpoints

### `GET /health`

`200`:

```json
{"status":"ok","service":"inference-usage-metering","version":"0.1.0"}
```

No auth, no database access.

### `GET /ready`

`200` when the database responds and the Alembic revision equals packaged head;
`503` otherwise.

```json
{
  "status": "ok",
  "service": "inference-usage-metering",
  "version": "0.1.0",
  "checks": {
    "database": {"status": "ok"},
    "migrations": {"status": "ok", "current": "0001_initial", "head": "0001_initial"}
  }
}
```

Failure example:

```json
{
  "status": "error",
  "checks": {
    "database": {"status": "error", "error_type": "OperationalError"},
    "migrations": {"status": "error", "current": null, "head": "0001_initial", "message": "..."}
  }
}
```

Raw connection strings and credentials are never returned.

### `GET /metrics`

Prometheus text exposition. Names use the `pai_metering_` prefix; labels are
bounded and never include tenant/event/key/request IDs. See README for the metric
list. `/metrics` is not itself recorded in HTTP request metrics.

## Pagination

`limit` and `offset` apply to grouped rows, key listings, and series. Maximum
page size is enforced with `422 limit_too_large`. Responses include
`meta.limit`, `meta.offset`, and `meta.has_more`. Ordering is deterministic as
documented per endpoint. The totals response is never paginated.

## Timestamps

- Clients must send timezone-aware RFC 3339 (`Z` or numeric offset).
- Naive timestamps are rejected.
- All output uses UTC with `Z`.
- Aggregation windows are half-open `[start, end)`.
- `completed_at >= started_at`.
- `duration_ms` mismatch over `ingestion.duration_mismatch_warning_ms` returns a
  warning but does not reject the event.

## Idempotency summary

- `event_id` is unique across the database.
- Same tenant + duplicate ID: `200`, `duplicate: true`, original retained.
- Different tenant + duplicate ID: `409`.
- Batch non-atomic: per-item results; atomic: all-or-nothing.
- Duplicate detection happens before any accounting change; retries do not
  double-count.

See [idempotency.md](idempotency.md).