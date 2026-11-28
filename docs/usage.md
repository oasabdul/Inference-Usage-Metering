# Usage

## Start the service

```bash
export PAI_CONFIG_FILE=examples/config.yaml
uv run usage-metering migrate --config "$PAI_CONFIG_FILE"
uv run usage-metering create-key --config "$PAI_CONFIG_FILE" \
  --tenant tenant_acme --scope ingest
uv run usage-metering serve --config "$PAI_CONFIG_FILE" --host 127.0.0.1 --port 8081
```

`create-key` prints the plaintext key once and warns that it cannot be shown
again. Store it securely. Only an Argon2id hash remains in the database.

## API keys and scopes

| Scope | Can ingest | Can read own tenant | Cross-tenant read | Keys/retention |
|---|---:|---:|---:|---:|
| `ingest` | yes | no | no | no |
| `read` | no | yes | no | no |
| `admin` | yes | yes | yes | yes |

Create keys with the CLI or the admin API:

```bash
usage-metering create-key --config "$PAI_CONFIG_FILE" \
  --tenant tenant_acme --scope read \
  --expires-at 2027-06-30 \
  --label "acme reporting"
```

Date-only expirations are interpreted as 23:59:59.999999 UTC on that date.
Expired and revoked keys return `401`. There is no in-place rotation; create a
replacement, migrate clients, then revoke the old key.

```bash
curl -sS -X POST http://127.0.0.1:8081/v1/keys \
  -H "Authorization: Bearer $ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"tenant_id":"tenant_acme","scope":"read","label":"api-created"}'
```

The response contains `api_key` once, plus the public key record and a warning.

List keys (admin, hashes never returned):

```bash
curl -sS 'http://127.0.0.1:8081/v1/keys?tenant_id=tenant_acme&limit=50' \
  -H "Authorization: Bearer $ADMIN_KEY"
```

Revoke (idempotent):

```bash
curl -sS -X DELETE http://127.0.0.1:8081/v1/keys/key_... \
  -H "Authorization: Bearer $ADMIN_KEY"
```

## Event schema

Example payload (token values are an illustrative shape, not a measurement):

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
  "started_at": "2026-11-28T10:00:00Z",
  "completed_at": "2026-11-28T10:00:02Z",
  "duration_ms": 2000,
  "status": "success",
  "runtime": "vllm",
  "gpu_node": "gpu-01",
  "usage_status": "available",
  "metadata": {"route": "chat-completions"}
}
```

| Field | Required | Rules |
|---|---|---|
| `event_id` | yes | `evt_<32 lowercase hex>`; global idempotency key |
| `request_id` | no | `req_<32 lowercase hex>` when present |
| `tenant_id` | no | Must match the key's tenant unless admin; defaults to principal tenant |
| `api_key_id` | no | `key_<32 hex>`; if supplied it must exist and belong to the resolved tenant; defaults to the authenticated key ID |
| `model` | yes | Non-blank, ≤200 printable characters |
| `input_tokens` | conditional | Non-negative integer or `null` |
| `output_tokens` | conditional | Non-negative integer or `null` |
| `total_tokens` | conditional | Non-negative integer or `null` |
| `started_at` | yes | RFC 3339 with offset; converted to UTC |
| `completed_at` | yes | RFC 3339 with offset; `>= started_at` |
| `duration_ms` | no | Non-negative integer; mismatch >5 s produces a warning |
| `status` | yes | `success`, `failed`, `cancelled`, `partial` |
| `runtime` | no | ≤64 characters, no control characters |
| `gpu_node` | no | ≤128 characters, no control characters |
| `usage_status` | yes | `available`, `unavailable`, `partial` |
| `metadata` | no | JSON object, canonical size ≤4096 bytes by default |

Unknown top-level fields are rejected. `additionalProperties` is effectively
false. Denylisted keys are rejected at any depth inside metadata.

### Token and usage rules

- `usage_status: available` requires all three token fields to be non-null.
- `usage_status: unavailable` requires all three to be null.
- `usage_status: partial` requires at least one known token field.
- Missing values remain null. The service does not interpolate, estimate, or
  convert them to zero.
- If all three token values are present and `total_tokens != input_tokens +
  output_tokens`, the event is accepted with a `total_tokens_mismatch` warning.
  The values are stored as supplied.
- Failed/cancelled/partial events may carry known tokens. They count as requests
  but are excluded from successful-token totals.

Warnings are returned in the ingest response and logged as warning codes with
event IDs; they are not stored. Investigate producer bugs when they appear.

### Content denylist

The default denylist rejects `prompt`, `prompts`, `system_prompt`, `messages`,
`completion`, `completions`, `response`, `responses`, `input`, `output`,
`authorization`, `api_key`, `apikey`, `prompt_text`, `completion_text`,
`request_body`, and `response_body`. Matching is case-insensitive and treats
hyphens/spaces as underscores.

This is defence in depth, not permission to send sensitive data under a
different key. Metadata must contain only small operational dimensions (route,
error class, retry count, etc.).

## Single ingestion

```bash
curl -sS -X POST http://127.0.0.1:8081/v1/events \
  -H "Authorization: Bearer $INGEST_KEY" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<'JSON'
{
  "event_id": "evt_0123456789abcdef0123456789abcdef",
  "tenant_id": "tenant_acme",
  "model": "chat",
  "input_tokens": 128,
  "output_tokens": 256,
  "total_tokens": 384,
  "started_at": "2026-11-28T10:00:00Z",
  "completed_at": "2026-11-28T10:00:02Z",
  "duration_ms": 2000,
  "status": "success",
  "usage_status": "available",
  "metadata": {}
}
JSON
```

First delivery:

```http
HTTP/1.1 201 Created
{"event_id":"evt_...","duplicate":false,"tenant_id":"tenant_acme","warnings":[]}
```

Retry (same or different payload):

```http
HTTP/1.1 200 OK
{"event_id":"evt_...","duplicate":true,"tenant_id":"tenant_acme","warnings":[]}
```

The original row is unchanged. Do not reuse event IDs across tenants; a
cross-tenant duplicate returns `409 event_id_conflict` without revealing the
owning tenant.

## Batch ingestion

```bash
curl -sS -X POST http://127.0.0.1:8081/v1/events/batch \
  -H "Authorization: Bearer $INGEST_KEY" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<'JSON'
{
  "events": [ { "event_id": "evt_...", "...": "..." } ],
  "atomic": false
}
JSON
```

- Maximum default: 500 events (`ingestion.max_batch_size`).
- Non-atomic mode: valid events are stored, invalid/conflicting events get
  per-item errors, and at least one error produces HTTP `207`. Order is preserved.
- Atomic mode: any invalid/conflicting item rolls back the whole batch and returns
  `422 atomic_batch_failed`; no events are committed.
- All-created batches return `201`; all-duplicate batches return `200`.
- Empty batches return `422 empty_batch`; oversized batches return
  `422 batch_too_large`.

Example result:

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

## Read an event

```bash
curl -sS http://127.0.0.1:8081/v1/events/evt_... \
  -H "Authorization: Bearer $READ_KEY"
```

Read keys see only their tenant. Another tenant's ID returns `404`; an ingest key
gets `403 insufficient_scope`. Admin can read any tenant. Event lookup includes
metadata; exports do not.

## Query usage

```bash
curl -sS 'http://127.0.0.1:8081/v1/usage?start=2026-11-01T00:00:00Z&end=2026-12-01T00:00:00Z&model=chat&status=success' \
  -H "Authorization: Bearer $READ_KEY"
```

Response shape:

```json
{
  "totals": {
    "requests": 10,
    "successful": 8,
    "failed": 1,
    "cancelled": 1,
    "partial": 0,
    "input_tokens": 1200,
    "output_tokens": 800,
    "total_tokens": 2000,
    "duration_ms_sum": 15000,
    "duration_ms_avg": 1500.0,
    "usage_coverage": 0.9,
    "available_usage_events": 9,
    "partial_usage_events": 0,
    "unavailable_usage_events": 1
  },
  "series": [],
  "meta": {"start": "...", "end": "...", "tenant_id": "tenant_acme", "granularity": "none", "...": "..."}
}
```

The numbers above are illustrative. Token totals in a real response come only
from stored successful events.

Query parameters:

| Parameter | Meaning |
|---|---|
| `tenant_id` | Admin only cross-tenant; tenant keys are pinned |
| `model` | Exact model alias |
| `api_key_id` | `key_<32 hex>` attribution filter |
| `status` | `success`, `failed`, `cancelled`, `partial` |
| `start`, `end` | RFC 3339; half-open `[start, end)`; default last 30 days |
| `granularity` | `none`, `day`, or `month` |
| `group_by` | Comma list of `tenant_id`, `model`, `api_key_id`, `status` |
| `limit`, `offset` | Page for series/grouped rows; max `aggregation.max_page_size` |

Dedicated endpoints:

```bash
GET /v1/usage/daily?group_by=model
GET /v1/usage/monthly?group_by=status
GET /v1/usage/models
GET /v1/usage/keys
GET /v1/usage/customers
```

- `/daily` rows have `date` (`YYYY-MM-DD`).
- `/monthly` rows have `month` (`YYYY-MM`).
- `/models` groups by `model` across all visible tenants for admin; a read key is
  restricted to its tenant.
- `/keys` groups by `api_key_id`; read keys see only keys from their own tenant's
  events, admin sees all tenants unless filtered.
- `/customers` groups by `tenant_id`; read keys see only their own row, admin sees
  all tenants.

Pagination metadata contains `limit`, `offset`, and `has_more`. There is no
total-group count; fetch `limit + 1` internally to determine `has_more`.

## Exports

```bash
curl -sS -D export.headers \
  'http://127.0.0.1:8081/v1/usage/export?format=csv&start=2026-11-01T00:00:00Z&end=2026-12-01T00:00:00Z' \
  -H "Authorization: Bearer $READ_KEY" -o usage.csv

curl -sS 'http://127.0.0.1:8081/v1/usage/export?format=json' \
  -H "Authorization: Bearer $READ_KEY" -o usage.json
```

- CSV: stable 16-column header (`event_id` through `received_at`), null tokens
  rendered as empty fields.
- JSON: `{"data":[event rows],"meta":{format,count,generated_at,filters,...}}`.
- `Content-Disposition: attachment; filename="usage-export-....csv|json"`.
- `X-Export-Rows` reports the pre-stream count.
- Metadata is never included.
- Exceeding `aggregation.max_export_rows` returns `422 export_too_large` before
  streaming. Narrow the range or raise the limit deliberately.
- Read keys export their tenant; admin exports all unless filtered.

CLI export bypasses HTTP authentication but still needs database access:

```bash
usage-metering export --config "$PAI_CONFIG_FILE" \
  --format json --output usage.json \
  --tenant tenant_acme \
  --start 2026-11-01T00:00:00Z --end 2026-12-01T00:00:00Z
```

With no `--start`/`--end`, the CLI exports all retained events. The API defaults
to the last 30 days.

## Retention

```bash
usage-metering retention --config "$PAI_CONFIG_FILE" --dry-run
usage-metering retention --config "$PAI_CONFIG_FILE" --days 30 --batch-size 500
```

Admin API:

```bash
curl -sS -X POST 'http://127.0.0.1:8081/v1/admin/retention/run' \
  -H "Authorization: Bearer $ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"days": 30, "batch_size": 1000, "dry_run": false}'
```

Cutoff is `started_at < now - days` in UTC. Each batch commits. Usage events are
deleted; keys and audit records remain. See [retention.md](retention.md).

## Health, readiness, and metrics

```bash
curl -sS http://127.0.0.1:8081/health
curl -sS http://127.0.0.1:8081/ready
curl -sS http://127.0.0.1:8081/metrics
```

`/health` does not touch the database. `/ready` returns `503` if the database is
unreachable or the Alembic revision differs from packaged head. `/metrics` is
unauthenticated Prometheus text exposition.

## Limits and errors

- Default request body limit: 1 MiB. Response: `413 request_too_large`.
- Default metadata limit: 4 KiB. Response: `422 metadata_too_large`.
- Default batch limit: 500. Response: `422 batch_too_large`.
- Default page limit: 1000. Response: `422 limit_too_large`.
- Default export limit: 100,000 rows. Response: `422 export_too_large`.
- Rate limits: `429 rate_limited`, `Retry-After`, and `X-RateLimit-*` headers.
- All errors use the JSON envelope in [api.md](api.md).

## Time semantics

- All stored and returned timestamps are UTC RFC 3339 with `Z`.
- Query windows use event `started_at`, not `received_at`.
- `start` is inclusive; `end` is exclusive.
- Daily/monthly buckets use UTC calendar boundaries.
- Late events are accepted and change historical windows. `received_at` preserves
  when the service first stored the event.

## Pagination

Grouped endpoints accept `limit` and `offset`. Values above
`aggregation.max_page_size` return `422 limit_too_large`; negative offsets are
rejected by request validation. Deterministic ordering:

- `/daily`: date ascending, then requested dimensions;
- `/monthly`: month ascending, then dimensions;
- `/models`: model ascending;
- `/keys`: `api_key_id` ascending;
- `/customers`: tenant ascending.

The totals object is not paginated. `series` in `/v1/usage` is paginated when
`granularity` or `group_by` is used.

## CLI reference

```text
usage-metering serve --config CONFIG [--host HOST] [--port PORT]
usage-metering migrate --config CONFIG
usage-metering validate --config CONFIG [--json]
usage-metering create-key --tenant TENANT --scope ingest|read|admin \
  [--expires-at DATE] [--label LABEL] [--config CONFIG]
usage-metering export --config CONFIG --format csv|json --output FILE \
  [--tenant TENANT] [--start TIME] [--end TIME] [--model MODEL] [--status STATUS]
usage-metering retention --config CONFIG [--days N] [--batch-size N] [--dry-run]
usage-metering demo [--output DIR]
usage-metering version
```

Exit codes: `0` success, `1` operational failure, `2` invalid configuration or
arguments. `serve` logs to stdout (JSON by default); other CLI commands log to
stderr so command data and the one-time key remain clean on stdout.