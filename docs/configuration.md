# Configuration

Configuration is a YAML document validated by Pydantic. Unknown keys are
rejected. Human-authored configuration follows the collection contract:

```yaml
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: production
spec:
  database:
    url: ${DATABASE_URL}
```

`apiVersion`, `kind`, `metadata`, and `spec` have defaults for convenience, but
production configuration should always set them explicitly. `metadata.labels`
is a free-form string map that is validated as strings but is not otherwise used
by the service.

## Precedence and sources

1. CLI flags (`--host`, `--port` for `serve`).
2. Environment variables (`DATABASE_URL`, `PAI_LOG_LEVEL`, etc.).
3. The YAML file.
4. Built-in defaults.

The configuration path is resolved from, in order: explicit `--config`, then
`METERING_CONFIG_FILE`, then `PAI_CONFIG_FILE`. With no path, built-in defaults
are used. A path that does not exist is an error.

`${VAR}` and `${VAR:-default}` interpolation is applied recursively to string
values before validation. An unset variable with no default is a configuration
error. Interpolation is textual; quote values that YAML would otherwise coerce.

```bash
usage-metering validate --config examples/config.yaml
usage-metering validate --config examples/config.yaml --json
```

`validate` does not connect to the database. Validation output redacts URL
passwords. Invalid input is reported by location and message; raw secrets or
request content are never echoed.

## Environment variables

| Variable | Effect |
|---|---|
| `METERING_CONFIG_FILE` | Default YAML path |
| `PAI_CONFIG_FILE` | Fallback YAML path |
| `DATABASE_URL` | Overrides `spec.database.url` when non-empty |
| `REDIS_URL` | Sets `spec.rate_limit.redis_url` |
| `METERING_HOST` | Overrides `spec.server.host` |
| `METERING_PORT` | Overrides `spec.server.port` |
| `PAI_SERVICE_NAME` | Overrides `spec.service_name` |
| `PAI_LOG_LEVEL` | `debug`, `info`, `warning`, `error` |
| `PAI_LOG_FORMAT` | `json` or `text` |
| `PAI_TENANT_ID` | Client-side producer convention; not read by the service |
| `PAI_MODEL_ID` | Client-side producer convention; not read by the service |

Environment variables win even when the YAML file hardcodes a database URL.
This is intentional for container deployments. Use interpolation
(`${DATABASE_URL:-sqlite:///./metering.db}`) when a local fallback is desired.

## Full reference

### Top level

| Key | Type | Default | Notes |
|---|---|---|---|
| `service_name` | string | `inference-usage-metering` | Logs and health responses |
| `environment` | string | `production` | Operator label; not enforced |
| `database` | object | see below | Persistence |
| `server` | object | see below | HTTP listener |
| `ingestion` | object | see below | Event validation |
| `auth` | object | see below | Argon2id parameters |
| `aggregation` | object | see below | Query/export limits |
| `retention` | object | see below | Deletion window |
| `rate_limit` | object | see below | Per-key limits |
| `logging` | object | see below | Structured output |

### `spec.database`

| Key | Type | Default | Notes |
|---|---|---|---|
| `url` | string | `sqlite:///./metering.db` | SQLite or PostgreSQL URL |
| `echo` | bool | `false` | SQL echo; do not enable in production |
| `pool_size` | int | `5` | PostgreSQL pool; ignored by SQLite |
| `max_overflow` | int | `10` | PostgreSQL pool |
| `pool_timeout_seconds` | number | `30` | SQLite busy timeout / PostgreSQL pool wait |
| `connect_timeout_seconds` | int | `10` | PostgreSQL connection timeout |

Accepted schemes: `sqlite`, `sqlite+pysqlite`, `postgresql`, `postgresql+psycopg`,
and `postgres`. `postgres://` and `postgresql://` are normalised to psycopg 3.
The PostgreSQL session time zone is pinned to UTC.

### `spec.server`

| Key | Type | Default | Notes |
|---|---|---|---|
| `host` | string | `127.0.0.1` | Listen address; use `0.0.0.0` in containers |
| `port` | int | `8081` | 1–65535 |
| `keep_alive_seconds` | int | `10` | Uvicorn keep-alive |
| `shutdown_timeout_seconds` | int | `30` | Graceful drain deadline |
| `max_body_bytes` | int | `1048576` | 1 MiB default; applies to all HTTP bodies |
| `docs_enabled` | bool | `true` | Enables `/docs` and `/openapi.json` |

### `spec.ingestion`

| Key | Type | Default | Notes |
|---|---|---|---|
| `max_batch_size` | int | `500` | Maximum events per batch request |
| `atomic_batch` | bool | `false` | Default when request omits `atomic` |
| `max_metadata_bytes` | int | `4096` | Canonical JSON size of `metadata` |
| `duration_mismatch_warning_ms` | int | `5000` | Warning threshold |
| `denied_metadata_keys` | list[string] | `[]` | Extra recursive denylist entries |

The built-in denylist always applies: `prompt`, `prompts`, `system_prompt`,
`messages`, `completion`, `completions`, `response`, `responses`, `input`,
`output`, `authorization`, `api_key`, `apikey`, `prompt_text`, `completion_text`,
`request_body`, and `response_body`. Matching is case-insensitive and treats
hyphens/spaces as underscores. Configured names are additive; they cannot remove
built-ins.

### `spec.auth`

| Key | Type | Default | Notes |
|---|---|---|---|
| `argon2_time_cost` | int | `3` | Argon2id iterations |
| `argon2_memory_kib` | int | `65536` | 64 MiB |
| `argon2_parallelism` | int | `4` | Threads/lanes |
| `argon2_hash_len` | int | `32` | Derived key bytes |
| `argon2_salt_len` | int | `16` | Salt bytes |
| `last_used_update_seconds` | int | `60` | Minimum interval for key last-used writes; `0` disables |
| `dummy_verify` | bool | `true` | Dummy Argon2 work for unknown IDs |

These parameters affect **new hashes**; existing hashes retain their embedded
parameters and remain verifiable. Lowering values reduces resistance to offline
guessing. Tune only with a security review. Tests use deliberately cheap values
in isolated SQLite databases.

### `spec.aggregation`

| Key | Type | Default | Notes |
|---|---|---|---|
| `default_page_size` | int | `100` | Used when `limit` is omitted |
| `max_page_size` | int | `1000` | Larger requests return `422 limit_too_large` |
| `max_export_rows` | int | `100000` | Checked before streaming |
| `export_chunk_size` | int | `1000` | DB fetch / CSV buffer batches |
| `default_window_days` | int | `30` | Used when `start` is omitted |

`default_page_size <= max_page_size` is enforced.

### `spec.retention`

| Key | Type | Default | Notes |
|---|---|---|---|
| `days` | int | `90` | Cutoff is `now - days` in UTC |
| `batch_size` | int | `1000` | IDs deleted per batch |

Automatic scheduling is not built in. Run `usage-metering retention` from cron,
systemd timers, or an orchestration job. See [retention.md](retention.md).

### `spec.rate_limit`

| Key | Type | Default | Notes |
|---|---|---|---|
| `enabled` | bool | `true` | Disable only for trusted isolated testing |
| `backend` | `memory` or `redis` | `memory` | Redis is optional |
| `redis_url` | string/null | `null` | Required when backend is redis |
| `ingest_per_minute` | int | `6000` | Per key |
| `read_per_minute` | int | `1200` | Read and admin routes |
| `max_buckets` | int | `10000` | Bounds in-memory state |
| `fail_closed` | bool | `true` | When Redis is unavailable |
| `redis_socket_timeout_seconds` | number | `1.0` | Connect/read timeout |

The in-memory limiter is sliding-window and per process. Redis uses fixed
one-minute counters and is not authoritative for API-key validity. If Redis is
configured but unreachable and `fail_closed` is true, requests receive
`503 rate_limit_unavailable`. If false, the limiter falls back to the local
in-memory limiter and logs one warning.

### `spec.logging`

| Key | Type | Default | Notes |
|---|---|---|---|
| `level` | `debug`/`info`/`warning`/`error` | `info` | Root log level |
| `format` | `json`/`text` | `json` | `json` is production default |

JSON logs contain `timestamp`, `level`, `service`, `version`, `message`, and
bounded context fields such as `request_id`, `tenant_id`, `event_id`, `model`,
`path`, `status_code`, and `duration_ms`. Bodies, prompts, completions, raw
authorization headers, and plaintext keys are never logged.

## Example: production PostgreSQL

```yaml
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: production
spec:
  database:
    url: ${DATABASE_URL}
    pool_size: 10
    max_overflow: 20
    connect_timeout_seconds: 5
  server:
    host: 0.0.0.0
    port: 8081
    max_body_bytes: 1048576
    docs_enabled: false
    shutdown_timeout_seconds: 30
  ingestion:
    max_batch_size: 500
    max_metadata_bytes: 4096
  aggregation:
    max_page_size: 1000
    max_export_rows: 100000
  retention:
    days: 90
    batch_size: 1000
  rate_limit:
    backend: redis
    redis_url: ${REDIS_URL}
    fail_closed: true
  logging:
    level: info
    format: json
```

Startup fails if the schema is not migrated or if Redis is configured without a
URL. Redis connectivity itself is checked when requests need the limiter, not at
startup; `/ready` covers database and migrations only. Monitor Redis readiness
through `pai_metering_rate_limit_rejections_total` and the `503` error rate.

## Secrets

- Do not commit `DATABASE_URL`, `REDIS_URL`, API keys, or passwords.
- Use a secret manager, systemd `EnvironmentFile` with `0600`, Kubernetes
  Secrets, or equivalent.
- `.env.example` contains placeholders only.
- Configuration printing and error messages redact URL passwords.
- `create-key` writes the plaintext key to stdout exactly once; redirect it to a
  protected location or pipe it directly into a secret manager.