# Troubleshooting

## First checks

```bash
uv run usage-metering version
uv run usage-metering validate --config /etc/inference-usage-metering/config.yaml --json
curl -sS http://127.0.0.1:8081/health
curl -sS http://127.0.0.1:8081/ready
```

`/health` proves the process is up. `/ready` checks the database and exact Alembic
revision. Do not send production traffic to an unready instance.

## Startup and migrations

### `database schema is not migrated`

The database has no `alembic_version` table or no applied revision.

```bash
usage-metering migrate --config CONFIG
```

Check that `DATABASE_URL`/`spec.database.url` points at the intended database. A
common error is a relative SQLite path differing between the migration shell and
the service working directory.

### `database schema revision ... does not match required head`

The installed package has a newer migration than the database.

```bash
usage-metering migrate --config CONFIG
```

Then restart. Rolling deployments must run migrations before starting the new
version. The service refuses to serve on a stale schema by design.

### Migration fails with permissions

The migration role needs DDL rights. Use a migration role with schema ownership,
or grant the required `CREATE`/`ALTER` privileges. The runtime role can be more
restrictive after migration.

### `database is unavailable; schema migrations could not be verified`

Check:

- PostgreSQL host/port/name from `DATABASE_URL`;
- password encoding in the URL (special characters must be percent-encoded or
  supplied through a secret manager);
- network policy/firewall and TLS settings;
- database max connections and pool settings;
- disk full / database starting up.

The startup error intentionally does not echo the URL or password. Logs contain
only the exception type.

## Authentication

| Response | Cause | Fix |
|---|---|---|
| `401 missing_api_key` | No `Authorization`/`X-API-Key` | Send a key |
| `401 malformed_api_key` | Wrong scheme or malformed key format | Use `Bearer key_<hex>.<secret>` |
| `401 invalid_api_key` | Unknown ID or failed hash | Re-create/reissue key; plaintext cannot be recovered |
| `401 api_key_expired` | Past `expires_at` | Create a replacement key |
| `401 api_key_revoked` | `revoked_at` set | Use a non-revoked key |
| `403 insufficient_scope` | Key lacks required scope | Use `ingest`, `read`, or `admin` as appropriate |
| `403 tenant_mismatch` | Tenant key used for another tenant | Use the correct tenant key; admins may cross tenants |

Keys are shown once. If lost, revoke and create a new one. Do not try to recover
the hash.

Authentication failures are logged with a reason and public key ID when parsed.
Check logs by `request_id`; never paste plaintext keys into tickets or logs.

## Tenant and attribution errors

### `422 api_key_not_found`

An event supplied `api_key_id` that is not a known metering key. Options:

- omit `api_key_id` to attribute to the ingest key;
- create/register the attribution key in metering;
- verify the ID was copied correctly.

### `422 api_key_tenant_mismatch`

The event tenant and the attribution key's tenant differ. Use a key belonging to
the event's tenant.

### `409 event_id_conflict`

The `event_id` already exists under another tenant. This is a producer defect or
an attempted poisoning. Do not retry. Generate a new ID only if this is truly a
new logical request; investigate ID generation/reuse.

## Validation

### `422 forbidden_field`

A denylisted key appeared at any depth in the event or metadata. Remove it.
Common accidental triggers:

- `metadata.prompt`
- nested `messages`
- `metadata.response_body`
- `authorization`
- custom names added in `ingestion.denied_metadata_keys`

If your operational metadata legitimately uses a denied word, rename the key to
a non-sensitive dimension (e.g. `error_class`), or change configuration after a
security review. Do not circumvent the intent by storing content under another
name.

### `422 unknown_field`

Unknown top-level fields are rejected. The response lists field names, not
values. Remove the field or use `metadata` for small operational dimensions.

### `422 invalid_event`

Check required fields and types:

- event ID format;
- RFC 3339 timestamps with offset;
- `completed_at >= started_at`;
- token rules for the chosen `usage_status`;
- non-negative integer tokens;
- valid status/usage status;
- metadata is a JSON object and under the size limit.

The error `details[].loc` identifies the field. Submitted values are not echoed.

### `422 metadata_too_large`

Default canonical JSON metadata limit is 4096 bytes. Move large payloads out of
metering. Never send content.

### `422 metadata_not_json`

Metadata must be JSON-serialisable, with no NaN/Infinity or custom Python objects.

### `400 invalid_json`

The request body is not valid JSON. Check Content-Type and producer serialization.
FastAPI validation errors for malformed JSON are normalized to this envelope.

### Duration warning

`duration_mismatch` means `duration_ms` differs from
`completed_at - started_at` by more than 5 seconds. The event is accepted. Fix
the producer's time source. `total_tokens_mismatch` warns when the supplied total
does not equal input + output; values are stored as supplied.

## Request limits

### `413 request_too_large`

Body exceeds `server.max_body_bytes` (default 1 MiB). Reduce the payload.

- Check the reverse-proxy body limit too.
- Do not increase the metering limit to accommodate prompts or bulk content; that
  violates the service's purpose.
- Batch events instead of sending oversized metadata.

### `422 batch_too_large` / `empty_batch`

Respect `ingestion.max_batch_size`; send at least one event. Split into multiple
requests using the same event IDs if retrying.

### `422 limit_too_large`

`limit` exceeds `aggregation.max_page_size`. Lower it or raise configuration
deliberately. Very large pages increase DB and memory pressure.

## Rate limiting

### `429 rate_limited`

Read `Retry-After` and `X-RateLimit-*`. Back off with jitter. Verify whether a
shared NAT/proxy is causing all clients to use one key. Increase
`ingest_per_minute`/`read_per_minute` only after capacity review.

### `503 rate_limit_unavailable`

The rate-limit backend is Redis, it is unreachable, and `fail_closed: true`.
Options:

- restore Redis connectivity;
- set `fail_closed: false` to fall back to per-process memory (documented risk);
- switch to the memory backend for a single-instance deployment.

The database remains authoritative for authentication; Redis only stores counters.
Rate-limit failures must not be confused with invalid keys.

## Database errors

### `503 database_unavailable`

Query the service logs for the exception type; the response intentionally hides
details. Check:

- database is running and accepting connections;
- pool exhaustion (slow exports/retention, many workers);
- max connections and statement timeouts;
- credentials/secret rotation;
- disk space;
- network/TLS.

### SQLite "database is locked"

SQLite supports one writer at a time. Causes: concurrent requests, long exports,
retention, external tooling, network filesystems.

- Use PostgreSQL for production concurrency.
- Avoid long read transactions that block writes.
- Keep the database on local disk, not a network share.
- Retry transient errors at the client if using SQLite in development.
- Do not run multiple workers against one SQLite file.

### Retention is slow or locks tables

Retention deletes in batches and commits each batch. Lower `batch_size` or run it
outside peak hours. Monitor lock waits and replication lag. Do not run concurrent
retention jobs unnecessarily.

On SQLite, `VACUUM` (manual) can shrink the file but blocks writes.

## Exports

### `422 export_too_large`

The pre-stream count exceeds `aggregation.max_export_rows` (default 100,000).

- Narrow `start`/`end`, tenant, model, or status;
- page through several exports by time;
- only then consider raising the limit, with memory/DB review.

### Export is empty

- API defaults to the last 30 days; events outside that window are excluded.
- The CLI defaults to all retained events unless `--start`/`--end` are given.
- Read keys see only their tenant.
- Check that events were actually stored (not duplicate/invalid).
- Check `started_at`, not `received_at`, is in the window.

### CSV looks truncated

The response is streamed. Check client timeouts and proxy buffering. The
`X-Export-Rows` header is the pre-stream count; concurrent inserts can make the
body longer or shorter than a later query. Retry with a narrower window for a
stable file.

## Metrics and readiness

- `/metrics` returns Prometheus text; scrape it directly, not through a browser
  cache.
- Missing `pai_metering_*` series: check the process, route traffic, and scrape
  target. Counters appear after the first matching request.
- `/ready` 503 with `migrations.current: null`: run migrations.
- `/ready` 503 with `database.status: error`: database connectivity.
- `/health` 200 but `/ready` 503 means the process is alive but not able to serve
  accounting traffic.

## Docker and Compose

- Container exits: inspect `docker compose logs metering`. Usually migration
  failure or unreachable PostgreSQL.
- Healthcheck fails: `/ready` requires DB and migration; check Compose service
  health and password interpolation.
- `read_only` with SQLite: provide a writable volume for `/app/data` or remove
  `read_only`.
- `POSTGRES_PASSWORD` must be set consistently for the database and app URL; the
  default in Compose is a development-only placeholder.
- Redis demo: the example Compose file mounts `config.postgres-redis.yaml`, which
  requires `REDIS_URL`. If Redis is intentionally absent, use the root Compose
  file or switch backend to memory.
- Image runs as UID 10001; mounted files must be readable.

## CLI problems

### `create-key` says schema not migrated

Run `usage-metering migrate --config ...` first with the same database URL.

### Key not printed

Plaintext is only printed once. If stdout was lost/redirected incorrectly, create
a new key and revoke the old one. Check shell redirection; logs go to stderr for
`create-key`, the key goes to stdout.

### `validate` fails on a password-containing URL

Validation redacts passwords in output, but the URL must still be valid and its
scheme accepted. Ensure special characters are percent-encoded, or use a secret
manager and environment variables.

### Demo fails

`usage-metering demo` requires only SQLite and write access to the output
directory. Check free disk space and that `--output` is writable. It does not use
PostgreSQL, Redis, Docker, or a GPU.

## When to collect diagnostics

When reporting an issue, include:

- version (`usage-metering version`);
- deployment mode (SQLite/PostgreSQL, workers, Redis);
- redacted configuration (never real URLs with passwords);
- the error envelope with `request_id`;
- relevant structured log lines by that request ID;
- `/ready` and `/metrics` excerpts;
- reproduction steps using synthetic data and fake keys.

Never include prompts, completions, real customer IDs, plaintext API keys, or
production database credentials.