# Retention

## What retention does

Retention deletes old rows from `usage_events` in bounded batches. It does **not**
delete API keys or audit records.

- Cutoff: `started_at < now - retention.days` (UTC).
- Default window: 90 days.
- Default batch size: 1000 events.
- Each batch is selected by ID, deleted, and committed.
- Dry runs count eligible rows without deleting anything.
- Every dry or real run appends an audit event (`retention.ran`).

The operation is not scheduled automatically. Run it from cron, systemd timers,
a Kubernetes CronJob, or your orchestration platform.

## Configuration

```yaml
spec:
  retention:
    days: 90
    batch_size: 1000
```

The admin API and CLI can override both per run, within validated bounds
(`days` 1–3650, `batch_size` 1–10,000).

## CLI

```bash
# Count only
usage-metering retention --config /etc/inference-usage-metering/config.yaml --dry-run

# Delete using configured defaults
usage-metering retention --config /etc/inference-usage-metering/config.yaml

# Override the window for one run
usage-metering retention --config /etc/inference-usage-metering/config.yaml \
  --days 30 --batch-size 500
```

Output is JSON with `cutoff`, `days`, `deleted`, `would_delete`, `dry_run`, and
`batches`. CLI exit code is non-zero on database/schema failure. Overrides are
validated against the same bounds as the admin API; an out-of-range value exits
`2` without opening the database.

## Admin API

```bash
curl -sS -X POST http://127.0.0.1:8081/v1/admin/retention/run \
  -H "Authorization: Bearer $ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"days": 30, "batch_size": 1000, "dry_run": true}'
```

Requires `admin`. Body fields are optional; defaults come from configuration.
Non-admin keys receive `403 insufficient_scope`.

Example response:

```json
{
  "cutoff": "2026-10-29T10:00:00.000000Z",
  "days": 30,
  "deleted": 0,
  "would_delete": 120,
  "dry_run": true,
  "batches": 0,
  "note": "Only usage events are deleted. API-key and audit records are retained. Confirm backup, accounting, and legal obligations before production use."
}
```

## Scheduling example

```cron
# 03:15 UTC daily, one scheduler only
15 3 * * * /opt/inference-usage-metering/.venv/bin/usage-metering retention \
  --config /etc/inference-usage-metering/config.yaml >> /var/log/metering-retention.log 2>&1
```

Run retention on one instance. The service has no distributed retention lock. If
multiple pods run the same cron job, you can still make progress (each batch
deletes eligible rows), but concurrent runs produce redundant work and audit
entries.

## Audit records

`audit_events` rows for key creation/revocation and retention are never removed
by this tool. That means:

- key lifecycle evidence survives usage retention;
- audit volume grows indefinitely unless operators add their own archival and
  deletion process;
- any external audit policy must be implemented deliberately, with legal review.

Retention does not delete API keys, including revoked and expired keys. This
preserves attribution and lifecycle history.

## Legal and accounting implications

Retention is **operational**, not a compliance guarantee. Before enabling it in
production:

- confirm contractual and statutory retention requirements;
- confirm tax/accounting record rules in each jurisdiction;
- decide whether event-level exports or snapshots must be archived before
  deletion;
- document who can trigger deletion and how it is audited;
- back up the database and test restore;
- consider whether late/backfilled events can arrive after deletion;
- define an audit-record retention policy outside this service.

Deletion is irreversible without a backup. A dry run is recommended before each
new retention configuration and after a long producer outage.

## Late events and cutoff

Cutoff uses event `started_at`, not `received_at`. A backfilled event with an old
`started_at` can be stored after a prior retention run and become immediately
eligible for the next run. If producers can be offline for long periods:

- fix the producer backlog before shortening retention;
- use a cutoff comfortably older than the maximum expected lag;
- monitor `received_at - started_at`;
- archive exports before the first aggressive retention run.

## Batched deletion mechanics

The implementation:

1. Selects up to `batch_size` event IDs where `started_at < cutoff`, ordered by
   `started_at, event_id`.
2. Deletes those IDs.
3. Commits.
4. Repeats until no rows are selected.

This bounds transaction size and lock duration. It is not a single atomic
snapshot: new eligible rows can appear between batches and will be picked up if
they match the fixed cutoff. The API/CLI invocation ends when no eligible rows
remain.

For very large databases, schedule retention outside peak hours and monitor
replication lag, lock waits, and disk I/O.

## Disk reclamation

Deleting rows does not necessarily return disk space immediately:

- PostgreSQL: autovacuum reclaims space for reuse; `VACUUM FULL` rewrites tables
  and requires exclusive locks. Prefer normal vacuum plus monitoring.
- SQLite: freed pages are reused; `VACUUM` can shrink the file but locks the
  database. `VACUUM` is not run automatically by this service.

Do not run aggressive vacuum operations concurrently with peak query traffic.

## Key rotation vs retention

Key lifecycle and usage retention are separate:

- revoke old keys after rotation; the key row remains;
- usage events continue to reference historical key IDs, which is desirable for
  attribution;
- audit records retain key creation/revocation evidence;
- deleting usage events does not invalidate keys.

## Verification

```bash
usage-metering retention --config "$PAI_CONFIG_FILE" --dry-run
```

Check the returned `would_delete` count and date range. Then run a bounded real
deletion and verify that:

- old events are gone;
- recent events remain;
- `SELECT COUNT(*) FROM api_keys` is unchanged;
- `SELECT COUNT(*) FROM audit_events` is unchanged or increased;
- `/v1/usage` reflects the expected window.

SQL examples:

```sql
SELECT MIN(started_at), MAX(started_at), COUNT(*) FROM usage_events;
SELECT COUNT(*) FROM api_keys;
SELECT COUNT(*) FROM audit_events;
```