# FAQ

Short answers for the questions that come up most often when operating the
metering service. Detailed contracts live in the linked documents.

## Idempotency

### What happens if I send the same `event_id` twice?

The first delivery inserts the row and returns `201` with `duplicate: false`.
A retry for the same tenant returns `200` with `duplicate: true`. The stored row
is not updated, so a retry cannot double-count requests or tokens. See
[Idempotency](idempotency.md).

### Is the duplicate payload compared with the original?

No. Retaining enough request material to compare payloads would conflict with the
no-content design. The first accepted event wins. Treat `event_id` as immutable
and generate a new ID only for a new logical inference request.

### Why did a retry return `409 event_id_conflict`?

`event_id` is globally unique. An existing event with the same ID belongs to a
different tenant. The service does not reveal the owning tenant and does not
overwrite the row. Retrying will not succeed; this usually indicates a producer
bug or ID reuse across tenants.

### Does a duplicate count in reports?

No. Duplicate deliveries are acknowledged but only the original stored row is
counted by `/v1/usage`. In a batch response, a duplicate is reported in
`summary.duplicate` and does not increase stored request counts.

### What if the client times out after sending?

Retry with the same `event_id`. The first attempt may already have committed;
the retry will report `duplicate: true`. Never regenerate the ID during a retry
of the same request.

## Tenants and scopes

### Which scope can do what?

| Scope | Ingest | Read own tenant | Read other tenants | Manage keys and retention |
|---|---:|---:|---:|---:|
| `ingest` | yes | no | no | no |
| `read` | no | yes | no | no |
| `admin` | yes | yes | yes | yes |

Admin implies every other scope. See [Usage](usage.md) and [Security](security.md).

### Why does my tenant key get `403 tenant_mismatch`?

An `ingest` key may only write events for its own tenant, and a `read` key is
always filtered to its own tenant. Supplying another tenant's ID in an event or
query is rejected rather than silently ignored. Use an admin key for legitimate
cross-tenant operations.

### Can an ingest key read usage back?

No. Ingestion and reporting are separate scopes so a compromised gateway key
cannot enumerate usage. Create a `read` key for reporting.

### What is `api_key_id` on an event used for?

It attributes usage to a key for `/v1/usage/keys`. If omitted, the authenticated
key is used. If supplied, it must exist and belong to the resolved tenant. An
admin key ingesting for another tenant is recorded as the attribution key unless
it supplies a valid key for that tenant.

### Do I need one tenant per customer?

Tenant IDs are the isolation and grouping boundary. Choose a stable
`tenant_<lowercase slug>` per customer or internal business unit and keep it out
of prompts and metadata. Renaming a tenant ID would break historical aggregation
and is not supported.

## Exports

### What is the difference between an export and the aggregation endpoints?

Exports stream raw usage events, including failed, cancelled, and partial
statuses. Aggregations count requests and apply the successful-token rule: only
`status=success` events contribute to token sums. Export row counts and
aggregate request counts can therefore match while token totals and status
breakdowns differ. See [Aggregations](aggregations.md).

### Why did my export return `422 export_too_large`?

The number of matching rows exceeds `aggregation.max_export_rows`. Narrow the
time range or filters, or deliberately raise the limit. The service checks the
count before streaming so clients receive a clear error instead of a truncated
file.

### Are exports tenant-scoped?

Yes. Tenant keys are filtered to their own tenant in the query layer. Admin keys
may export all tenants or pass `tenant_id` to narrow the export.

### Does CSV include a header and stable columns?

Yes. The CSV has a fixed header and UTC timestamps. JSON exports use a
`data`/`meta` envelope with the same row objects. Both are streamed and use
`Content-Disposition` with a generated filename.

### Can exports include prompts or completions?

No. Those fields do not exist in the schema and are rejected at ingestion. An
export contains accounting metadata only.

### Which timestamp decides inclusion?

Exports and aggregations use `started_at` with half-open windows:
`started_at >= start` and `started_at < end`. A late-arriving event can therefore
change a previously exported historical window.

## Retention

### What does retention delete?

Only rows in `usage_events` older than the cutoff. API keys and audit records are
retained so key lifecycle and retention evidence survive usage deletion. See
[Retention](retention.md).

### Is retention reversible?

No. Deleted usage events cannot be restored without a database backup or a
previously archived export. Run a dry run before changing the window and confirm
backup, accounting, and legal requirements first.

### Which timestamp is compared with the cutoff?

`started_at`, not `received_at`. A backfilled event with an old `started_at` can
be stored after a retention run and become immediately eligible for the next one.
Keep the cutoff comfortably older than the maximum expected producer lag.

### Can retention delete a key or audit record?

No. Revoked and expired keys remain, and audit records for key lifecycle and
retention runs are not removed by this tool. Audit volume therefore grows unless
operators implement a separate archival policy.

### Does retention run automatically?

No. Invoke it from your scheduler (cron, systemd timer, Kubernetes CronJob) or
the admin API. There is no distributed lock, so prefer a single scheduler; concurrent
runs make progress but duplicate work and audit entries.

### Why do some token totals stay `NULL` after an export or report?

Missing upstream usage is stored as `NULL`, never as zero. A sum over no known
values returns `NULL`, and `usage_coverage` shows how much of the window had
complete `usage_status=available` usage. Use `COALESCE` only if your accounting
rules explicitly define an unknown value as zero; the service will not make that
assumption for you.
