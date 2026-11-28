# Idempotency

## Guarantee

`event_id` is the unique primary key of `usage_events` across the entire
database. A retry with the same ID never inserts a second row and never
double-counts requests or tokens.

```sql
INSERT INTO usage_events (...) VALUES (...)
ON CONFLICT (event_id) DO NOTHING;
```

The application inspects the affected row count inside one transaction. The
producer chooses the ID once per logical request.

## Single-event responses

| Situation | HTTP | Body |
|---|---:|---|
| First insert | `201` | `{"event_id":"...","duplicate":false,...}` |
| Same tenant retry | `200` | `{"event_id":"...","duplicate":true,...}` |
| Different tenant claims same ID | `409` | `{"error":{"code":"event_id_conflict",...}}` |
| Same tenant, different payload | `200` | `duplicate:true`; original row retained |
| Invalid first delivery | `422` | No row inserted |
| Auth/scope/tenant failure | `401`/`403` | No row inserted |

### Payload comparison

The service does **not** compare a duplicate payload to the original. Storing or
hashing enough of a request to compare payloads would risk retaining content. The
first accepted event wins. Producers must treat `event_id` as immutable:

- Generate a new random `evt_` ID for every logical inference request.
- Reuse that exact ID for network retries and queue redeliveries.
- Never reuse it for a different customer, model, or request.
- Use `request_id` for correlation; it is not an idempotency key.

### Cross-tenant conflicts

Because `event_id` is globally unique, a tenant could otherwise pre-empt or probe
another tenant's IDs. If an existing event belongs to a different tenant, the
service returns `409` without identifying the owner. In batches, this is a
per-item error; in atomic mode it fails the batch.

Producers should treat `409` as a defect, not a transient error. Retrying it
forever will not succeed.

## Batch semantics

### Non-atomic (default)

- Items are validated and resolved independently.
- Per-row `ON CONFLICT` handles duplicates.
- Valid items commit; invalid/conflicting items are reported in order.
- HTTP `207` when any item errors; `201` when any created and none errored; `200`
  when all were duplicates.
- One database transaction covers the batch, with per-row conflict handling.
  Unexpected database failure (not ordinary duplicate/validation) returns an
  error and rolls back the batch.

```json
{
  "results": [
    {"event_id":"evt_a","status":"created","duplicate":false},
    {"event_id":"evt_a","status":"duplicate","duplicate":true},
    {"event_id":"evt_b","status":"error","error":{"code":"invalid_event"}}
  ],
  "summary": {"received": 3, "created": 1, "duplicate": 1, "errors": 1},
  "atomic": false
}
```

Request order is preserved. Each duplicate still counts as a received item but
not a stored request.

### Atomic (`atomic: true`)

- Every item is validated and resolved before insertion.
- Any validation, attribution, or cross-tenant conflict error aborts the batch.
- The transaction rolls back; HTTP `422 atomic_batch_failed` includes item
  details.
- Same-tenant duplicates are not errors; existing rows remain untouched.
- On success, status follows the non-atomic rules (`201` if anything created,
  `200` if all duplicates).

Atomic mode is intended for producers that need all-or-nothing acknowledgement.
It has a larger validation memory footprint but the batch size is bounded.

## Transactions and failure visibility

- A committed event is durable subject to the database's durability settings.
- If the client times out before reading the response, the event may still have
  been committed. Retry with the same `event_id`; the response will report
  `duplicate: true`.
- If the database is unavailable, the request returns `503` and no event is
  acknowledged. Retry later with the same ID.
- The service never performs automatic retries of client requests.

## Late and out-of-order events

- `started_at` may be in the past; late events are accepted.
- `received_at` records the actual receipt time.
- Reports use `started_at`, so a late event changes historical windows. This is
  documented and intentional.
- A very late event older than the retention cutoff can be stored and then be
  immediately eligible for the next retention run. Operators should account for
  producer backlog when choosing retention.

## Producer retry pattern

```text
event = build_event_once()
for attempt in 1..N:
    response = POST /v1/events
    if 200 or 201: done
    if 400/401/403/409/422: do not retry blindly; fix or alert
    if 429: sleep(Retry-After)
    if 5xx or network error: exponential backoff with jitter, reuse event
```

Use bounded retries and a dead-letter queue. Never regenerate `event_id` during
retry of the same logical request.

## Exactly-once caveats

The storage operation is effectively exactly-once for a given `event_id`. This
does **not** make a producer's whole pipeline exactly-once:

- A producer may fail before generating/sending an event.
- A producer may generate two IDs for one request.
- A retry with a *new* ID is a new event.
- External usage reports may already be missing or wrong.

The guarantee is duplicate suppression for a stable ID, not proof that every
inference request was observed. Monitor request emission at the gateway and
compare gateway request counters with metering request counts.