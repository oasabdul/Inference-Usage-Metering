# Aggregation Rules

This document defines the accounting semantics precisely. All examples that show
numbers are illustrative shapes, not measurements.

## Time windows

- All calculations use UTC.
- Base timestamp: `usage_events.started_at` (event time), not `received_at`.
- Intervals are half-open: `started_at >= start AND started_at < end`.
- Default `end` is now; default `start` is `end - aggregation.default_window_days`
  (30 days by default).
- `start >= end` returns `422 invalid_time_range`.
- Daily buckets: UTC calendar day (`YYYY-MM-DD`).
- Monthly buckets: UTC calendar month (`YYYY-MM`).
- PostgreSQL sessions are pinned to UTC; SQLite stores naive UTC and interprets
  it as UTC.

Late events are included based on `started_at`, so historical reports can change
after the original period closes. `received_at` lets you detect this separately.

## Request counts

For every row of the filtered set:

| Field | SQL semantics |
|---|---|
| `requests` | `COUNT(*)` |
| `successful` | count where `status='success'` |
| `failed` | count where `status='failed'` |
| `cancelled` | count where `status='cancelled'` |
| `partial` | count where `status='partial'` |

Duplicate deliveries are not rows, so they cannot inflate counts.

If a `status` filter is supplied, the other status counts in that filtered result
are zero or reduced accordingly. `requests` always means rows in the current
filtered set.

## Token totals

Token totals are **successful-only**:

```text
input_tokens  = SUM(input_tokens)  WHERE status = 'success'
output_tokens = SUM(output_tokens) WHERE status = 'success'
total_tokens  = SUM(total_tokens)  WHERE status = 'success'
```

Consequences:

- A failed request with known tokens still contributes to `requests`,
  `failed`, and usage counts, but not to successful-token totals.
- Cancelled and partial requests also contribute no successful tokens.
- Unknown values are ignored by `SUM`.
- If there are no non-null known values under the successful-only rule, the sum
  is `NULL`. It is **not** converted to zero.
- A known success value of `0` contributes zero normally.

This is an accounting-policy choice. If an operator needs all-status token
consumption, they must derive it from event exports with an explicit documented
policy; this API does not silently provide it.

The demo prints a mix of success/failed/cancelled/partial events and demonstrates
that successful tokens exclude the failed/partial records.

### Inconsistent totals

`total_tokens` is stored as supplied. If all three values are present and
`total_tokens != input_tokens + output_tokens`, the event is accepted and the
response includes a `total_tokens_mismatch` warning. Aggregations sum the stored
`total_tokens`; they do not recompute it.

## Usage coverage

`usage_status` describes what the producer knows about token usage, independent
of request status:

| `usage_status` | Meaning |
|---|---|
| `available` | All three token fields known (required) |
| `partial` | At least one known, at least one null |
| `unavailable` | All null |

Counts:

```text
available_usage_events   = COUNT(*) WHERE usage_status = 'available'
partial_usage_events     = COUNT(*) WHERE usage_status = 'partial'
unavailable_usage_events = COUNT(*) WHERE usage_status = 'unavailable'
usage_coverage           = available_usage_events / requests
```

`usage_coverage` is `0.0` for an empty result. It is rounded to six decimal
places. A failed request with complete upstream usage counts as available for
coverage, even though its tokens do not contribute to successful-token totals.

Coverage tells you how much of the request population has complete usage
metadata. It does not estimate missing tokens and does not prove that the known
values are correct.

## Duration

```text
duration_ms_sum = SUM(duration_ms) over all statuses with non-null duration
duration_ms_avg = AVG(duration_ms) over the same set
```

Missing duration is excluded. The event schema warns when `duration_ms` differs
from `completed_at - started_at` by more than
`ingestion.duration_mismatch_warning_ms` (5000 ms by default), but stores the
supplied duration. The service does not replace it with a derived value.

## Grouping

Supported dimensions, in canonical order:

1. `tenant_id`
2. `model`
3. `api_key_id`
4. `status`

`group_by=model,status` returns one row per model/status combination. Requested
order does not matter; output order is canonical and deterministic.

Dedicated groups:

- `/v1/usage/daily`: UTC day + requested dimensions
- `/v1/usage/monthly`: UTC month + requested dimensions
- `/v1/usage/models`: model only
- `/v1/usage/keys`: API key only
- `/v1/usage/customers`: tenant only
- `/v1/usage?granularity=day|month&group_by=...`: period + dimensions
- `/v1/usage?group_by=...` with `granularity=none`: dimensions only

No grouping means totals only. Totals are computed independently of the
series/grouped query, so page offsets do not change totals.

## Filters and tenancy

The route resolves an effective tenant before building SQL:

- Admin with no `tenant_id`: all tenants.
- Admin with `tenant_id`: that tenant.
- Read key: always its own tenant; requesting another returns `403`.
- `model`, `api_key_id`, and `status` are exact filters.
- A read key can use `tenant_id` equal to its own tenant.
- Admin-only cross-tenant filtering is reflected in `meta.tenant_id`.

Query-layer functions receive explicit filters and apply the tenant predicate
again; this is deliberate defence in depth.

## Pagination

Grouped rows support `limit`/`offset`:

- `limit` default: `aggregation.default_page_size` (100)
- maximum: `aggregation.max_page_size` (1000)
- exceeding maximum: `422 limit_too_large`
- `offset >= 0`
- `has_more` is true if another row exists beyond the page
- no total-group count is returned

Ordering:

- daily: date ascending, then canonical dimensions
- monthly: month ascending, then canonical dimensions
- models: model ascending
- keys: `api_key_id` ascending
- customers: tenant ascending
- granularity `none` + dimensions: canonical dimensions

Totals are not paginated.

## Response fields

Every metric row/totals object contains:

```json
{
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
}
```

These values correspond to the synthetic demo events. They are not inferred from
production inference. Real responses use only stored values.

`meta.token_accounting` and `meta.usage_coverage_definition` repeat the rules in
machine-readable responses for client clarity.

## Worked example

Events in a UTC day:

| Event | Status | Usage | input | output | total |
|---|---|---|---:|---:|---:|
| A | success | available | 10 | 20 | 30 |
| B | failed | available | 5 | 5 | 10 |
| C | partial | partial | 50 | null | null |
| D | cancelled | unavailable | null | null | null |

Totals:

- `requests=4`
- `successful=1`, `failed=1`, `partial=1`, `cancelled=1`
- `input_tokens=10`, `output_tokens=20`, `total_tokens=30` (A only)
- `available_usage_events=2` (A and B)
- `partial_usage_events=1`, `unavailable_usage_events=1`
- `usage_coverage=0.5`

If the filter is `status=failed`, the result has `requests=1`, `failed=1`,
`usage_coverage=1.0`, and all token sums `NULL` because no successful events
remain. That is intentional: failed tokens are not successful-token consumption.

## Late-arrival effects

Reports are recomputed from stored events. A late success event increases request
counts, successful tokens, duration, and coverage for its `started_at` window.
Operators should:

- monitor `received_at - completed_at` lag;
- treat closed-period reports as provisional if producers can lag;
- export and snapshot accounting results when a period is finalised;
- never use retention to “fix” late events without understanding producer
  backlogs.

## Export relationship

Exports are **event-level**, not aggregated. JSON and CSV include null tokens as
null/empty so downstream systems can apply their own policy. Aggregation rules in
this document do not automatically apply to exported rows.