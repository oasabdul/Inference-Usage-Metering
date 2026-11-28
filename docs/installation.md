# Installation

## Requirements

- Python 3.11, 3.12, or 3.13.
- SQLite for local development, tests, and the demo.
- PostgreSQL 14+ for production accounting.
- Optional: Redis 6+ for shared rate-limit counters.
- No GPU is required. This service never performs inference.

## Install with uv (recommended)

```bash
cd inference-usage-metering
uv venv
uv pip install -e '.[dev]'
uv run usage-metering version
```

The repository pins dependencies in `uv.lock`. For a reproducible checkout:

```bash
uv sync --locked --extra dev
```

## Install with pip

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install .
usage-metering version
```

Optional Redis support:

```bash
pip install 'inference-usage-metering[redis]'
```

The PostgreSQL driver (`psycopg`) is a base dependency. SQLite uses Python's
standard library driver.

## PostgreSQL

Create a dedicated least-privilege database and role:

```sql
CREATE ROLE metering LOGIN PASSWORD 'replace-with-a-secret';
CREATE DATABASE metering OWNER metering;
```

Set the connection URL outside configuration files:

```bash
export DATABASE_URL='postgresql://metering:replace-with-a-secret@127.0.0.1:5432/metering'
```

`postgresql+psycopg://`, `postgresql://`, and `postgres://` URLs are normalised
to the psycopg 3 driver. IPv6, TLS query parameters, and connection timeouts are
supported through standard libpq URL options. The engine pins the PostgreSQL
session time zone to UTC so daily/monthly aggregation is deterministic.

The role needs permission to create/alter tables during migration. For a
strictly separated production setup, run migrations with a migration role, then
serve with a runtime role that only has `SELECT`, `INSERT`, and `DELETE` on the
needed tables (plus `UPDATE` on `api_keys.last_used_at` and `revoked_at`, and
`SELECT/INSERT` on audit tables).

## Run migrations

Migrations are explicit; the service never auto-migrates.

```bash
export PAI_CONFIG_FILE=/etc/inference-usage-metering/config.yaml
usage-metering migrate --config "$PAI_CONFIG_FILE"
```

Startup and `GET /ready` verify that the database is exactly at the packaged
Alembic head. If the revision is missing or stale, the service refuses to serve.
This is deliberate fail-closed behaviour.

Manual Alembic use is also supported:

```bash
DATABASE_URL='postgresql://...' uv run alembic upgrade head
```

## Create the first ingest key

```bash
usage-metering create-key --config "$PAI_CONFIG_FILE" \
  --tenant tenant_acme --scope ingest
```

The plaintext key is printed once. Only its Argon2id hash is stored. Copy it
into the gateway's secret manager immediately.

Create separate keys per tenant and scope. Admin keys should be rare and
network-restricted.

## Serve

```bash
usage-metering serve --config "$PAI_CONFIG_FILE" \
  --host 0.0.0.0 --port 8081
```

`serve` supports `SIGTERM` and `SIGINT`, stops accepting new requests, drains
in-flight work, closes the rate limiter, and disposes the SQLite/PostgreSQL
engine. Configure the drain deadline with `server.shutdown_timeout_seconds`.

Logs are JSON Lines on stdout by default. `PAI_LOG_FORMAT=text` is a development
mode. The CLI never logs the plaintext key printed by `create-key`.

## Health checks

- Liveness: `GET /health` → `200 {"status":"ok",...}`
- Readiness: `GET /ready` → `200` when the database responds and migrations are
  at head; `503` otherwise.
- Metrics: `GET /metrics` in Prometheus text format.

Use `/ready`, not `/health`, for load-balancer readiness.

## systemd example

```ini
[Unit]
Description=Inference usage metering
After=network-online.target
Wants=network-online.target

[Service]
User=metering
Group=metering
WorkingDirectory=/opt/inference-usage-metering
EnvironmentFile=/etc/inference-usage-metering/metering.env
ExecStartPre=/opt/inference-usage-metering/.venv/bin/usage-metering migrate --config /etc/inference-usage-metering/config.yaml
ExecStart=/opt/inference-usage-metering/.venv/bin/usage-metering serve --config /etc/inference-usage-metering/config.yaml --host 127.0.0.1 --port 8081
Restart=on-failure
RestartSec=5
TimeoutStopSec=45
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/inference-usage-metering
ProtectHome=true

[Install]
WantedBy=multi-user.target
```

Put secrets in `/etc/inference-usage-metering/metering.env` with mode `0600`.
Never put `DATABASE_URL` credentials in committed YAML.

## Docker

The image runs as UID/GID `10001`, exposes port `8081`, and has a built-in
health check.

```bash
docker build -t inference-usage-metering:0.1.0 .
docker run --rm \
  -e DATABASE_URL='postgresql://metering:secret@host.docker.internal:5432/metering' \
  inference-usage-metering:0.1.0 migrate --config /app/config.yaml

docker run --rm -p 8081:8081 \
  -e DATABASE_URL='postgresql://metering:secret@host.docker.internal:5432/metering' \
  inference-usage-metering:0.1.0
```

The image does not auto-migrate; startup intentionally fails closed on a stale
schema. Compose performs the migration step automatically. For a production-like
stack with PostgreSQL:

```bash
POSTGRES_PASSWORD='choose-a-strong-password' docker compose up --build
```

The Compose command runs `migrate` before `serve`. The root stack uses PostgreSQL
and the in-memory rate limiter. `examples/docker-compose.yml` adds Redis and
mounts `examples/config.postgres-redis.yaml`.

For SQLite in Docker, set `DATABASE_URL=sqlite:////app/data/metering.db`, provide
a writable volume at `/app/data`, and do not use `read_only: true`.

## Reverse proxy and TLS

The service does not terminate TLS. Put it behind a trusted reverse proxy or
service mesh, enforce authentication on admin routes, and restrict `/metrics`,
`/ready`, `/docs`, and `/openapi.json` if they should not be public. Preserve the
`Authorization` header and set appropriate request-body limits at the proxy.

## Verify installation

```bash
uv run ruff check .
uv run mypy src
uv run pytest -m "not integration and not gpu" -q
uv run usage-metering demo
```

`usage-metering demo` uses only SQLite and in-process ASGI calls. It creates
synthetic events, prints reports and exports, and requires no external service.

## Upgrades

1. Back up the database.
2. Stop or drain the old service.
3. Run `usage-metering migrate --config ...`.
4. Start the new version.
5. Check `/ready` and `/metrics`.

Rolling upgrades across schema-changing releases require a compatible migration
window. This initial release has a single migration and no online-upgrade
guarantees beyond PostgreSQL's normal transactional DDL.