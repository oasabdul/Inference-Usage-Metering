# Security and Tenant Isolation

This document describes the implemented controls, deployment expectations, and
explicit limitations. It is not a substitute for a deployment-specific threat
model or security review.

## Security objectives

1. Prevent a tenant from reading or writing another tenant's usage.
2. Prevent plaintext API keys from being stored or logged.
3. Prevent prompts, completions, request bodies, and credentials from entering
   the accounting system.
4. Keep accounting records accurate despite duplicate delivery and failures.
5. Bound resource use (body size, batch/page/export size, rate-limit memory).
6. Fail closed when schema migrations are missing or the database is unavailable.

## Authentication

### Key format and storage

```text
plaintext: key_<32 lowercase hex>.<url-safe secret>
public ID: key_<32 lowercase hex>
```

- Generated with `secrets` (128-bit key ID, 256-bit secret).
- The complete plaintext is hashed with Argon2id; only the encoded hash is stored.
- Argon2 defaults: memory 64 MiB, time cost 3, parallelism 4, hash length 32,
  salt length 16. These are configurable for new keys.
- Verification is performed by the Argon2 library, not string equality.
- Unknown key IDs execute a dummy Argon2 verification, reducing timing signals
  that could reveal whether an ID exists.
- Hash and plaintext are never included in responses, logs, metrics, or audit
  details. `create-key` and `POST /v1/keys` show plaintext once.

### Expiration and revocation

- Authentication first verifies the hash, then checks revocation, then expiry.
  A caller without the secret learns only `invalid_api_key`.
- Expired keys return `401 api_key_expired`.
- Revoked keys return `401 api_key_revoked`.
- Revocation is immediate for subsequent requests.
- Key rows are never deleted by the service; attribution and audit survive.
- Rotation is create-replace-revoke; there is no in-place secret change.

### Key scopes

| Scope | Cross-tenant | Ingest | Read | Admin |
|---|---:|---:|---:|---:|
| `ingest` | no | yes | no | no |
| `read` | no | no | yes | no |
| `admin` | yes | yes | yes | yes |

Admin implies every scope. Admin endpoints explicitly require admin; a read key
cannot manage keys or retention.

## Tenant isolation

Tenant identity comes from the authenticated key and is never trusted solely from
the request body.

- An ingest key may omit `tenant_id` (resolved from the key) or provide the same
  tenant. Another tenant → `403 tenant_mismatch`.
- An admin may select another tenant. If it supplies `api_key_id`, that key must
  belong to the selected tenant; if omitted, the admin key itself is stored as
  service attribution.
- Read keys are pinned to their tenant for events, usage, aggregations, and
  exports. Requesting another tenant → `403 tenant_mismatch`.
- Event lookup for another tenant returns `404 event_not_found`.
- Query functions apply the tenant predicate themselves, in addition to the API
  dependency. Tests cover both layers.
- `event_id` is globally unique. A duplicate belonging to another tenant returns
  `409 event_id_conflict` without revealing the owner, preventing cross-tenant
  overwrite and limiting probe information.
- A provided event `api_key_id` must exist and belong to the resolved tenant;
  otherwise `422 api_key_not_found` / `422 api_key_tenant_mismatch`.

This is **logical** isolation in one database. It is not physical isolation,
separate clusters, row-level security, or a guarantee against a compromised
service process/credential.

## Content protection

- Event schema is strict; unknown top-level fields are rejected.
- The recursive metadata denylist rejects prompt/completion/credential-like keys
  at any depth. Matching is case-insensitive and normalises hyphens/spaces to
  underscores.
- The database schema has no content columns.
- Logs never include request bodies, prompts, completions, message arrays, or raw
  authorization headers. Error details include field locations and validation
  messages, not submitted values.
- Exports exclude `metadata`; event retrieval includes metadata for the owning
  tenant, so producers must still send only operational metadata.
- The service cannot inspect arbitrary *values* under innocuous metadata keys.
  Denylisting is defence in depth, not proof of non-sensitivity. Producer
  discipline is required.

## Request and resource controls

- Maximum body size (default 1 MiB), enforced for declared and chunked bodies.
- Maximum batch size (default 500).
- Maximum metadata size (default 4 KiB).
- Maximum page size (default 1000) and export rows (default 100,000).
- Bounded in-memory rate-limit buckets (default 10,000 keys) with a one-minute
  sliding window per key and endpoint class.
- Redis rate-limit counters are optional. Redis is **never** the source of truth
  for API-key validity. On backend failure, the default is fail closed; an
  explicit fail-open setting falls back to local limits.
- Request timeouts and connection pools are bounded in the database driver and
  reverse proxy. Uvicorn graceful shutdown drains connections.
- SQL/ORM queries are parameterised; no raw user input is concatenated.
- The API does not execute user-supplied expressions, filters, or SQL.

## Logging and metrics

- JSON Lines to stdout by default; text for development.
- Required fields: timestamp, level, service, version, message.
- Bounded context: request_id, tenant_id, model, event_id, node_id, error_type,
  key_id, reason, method, path, status_code, duration_ms, count, rows, format.
- The formatter ignores arbitrary extra keys, reducing accidental secret leakage.
- Error handlers log only exception types, not SQL parameters or stack content.
- Authentication failures log the public key ID when parsed and a reason, never
  the key or raw header.
- Prometheus labels never contain tenant/event/key/request IDs, paths with IDs, or
  user input. Route templates are used for paths.
- `/metrics` is unauthenticated; restrict it at the network edge if needed.

## Administrative surface

- `/v1/keys` and `/v1/admin/retention/run` require `admin`.
- Admin keys should be few, short-lived where possible, stored in a secret
  manager, and restricted by network policy.
- `/docs`, `/openapi.json`, `/health`, `/ready`, and `/metrics` are unauthenticated
  by design. Disable docs with `server.docs_enabled: false` if they should not be
  visible.
- There is no UI or session cookie, so CSRF is not applicable to the API itself.
  A reverse proxy must not add ambient cookie authentication that changes this.

## Deployment guidance

- Terminate TLS at a trusted proxy; never expose plaintext HTTP to untrusted
  networks.
- Use PostgreSQL with a dedicated role. The runtime role needs only required
  DML, not superuser or schema ownership; run migrations with a separate role if
  your platform supports it.
- Use Redis with authentication/TLS where available; restrict network access.
  Redis is a cache/counter store only.
- Use a secret manager for `DATABASE_URL`, `REDIS_URL`, and gateway keys.
- Back up the database, restrict backups, and test restores.
- Apply network policies so only gateways/metering operators can reach ingest and
  admin routes.
- Set container `no-new-privileges`, non-root UID, read-only root filesystem where
  possible, and resource limits.
- Monitor authentication failures, 403/409/413/429/503 rates, retention, disk,
  and replication.
- Keep dependencies patched; CI builds and scans where practical. This repository
  does not currently pin a vulnerability scanner.

## Threat considerations

| Threat | Control / residual risk |
|---|---|
| Stolen ingest key | Can write events for one tenant only; rate limited; revoke and rotate. Cannot read. |
| Stolen read key | Can read one tenant's usage; revoke. Admin compromise is broader. |
| Online key guessing | 256-bit secrets, Argon2id, dummy verification, rate limits. |
| Offline hash cracking | Argon2id with 64 MiB memory; tune higher for high-value deployments. |
| Cross-tenant query | Enforced at API + query layers; tested. Compromised process can bypass. |
| Event ID poisoning | Global uniqueness + 409 on cross-tenant conflicts; random 128-bit IDs. |
| Content leakage via metadata | Recursive denylist + schema; values under benign keys remain producer responsibility. |
| Log leakage | Bounded fields, no body logging, sanitised errors; log aggregation access still matters. |
| DoS by huge bodies/batches | Body/batch/page/export limits; rate limiting; reverse-proxy limits recommended. |
| Redis outage | Fail closed by default; no auth dependency on Redis. |
| Database compromise | Exposes usage metadata and hashes, not prompts/completions. Hashing still protects keys. |
| Replay of a valid request | Idempotency prevents double counting; timestamps may be old by design. |
| Retention mistake | Dry run, audit, backups; deletion is irreversible. |
| Supply-chain compromise | Standard dependency management; no signed images/SBOM in 0.1.0. |

## Incident response

1. Revoke affected API keys (`DELETE /v1/keys/{key_id}` or direct admin action).
2. Rotate database/Redis credentials and restrict network access.
3. Preserve audit records and relevant logs without copying content (there should
   be none).
4. Identify affected tenant/time ranges from usage and audit tables.
5. Restore from backups if accounting integrity is in doubt.
6. Review rate-limit, 409, 413, and auth-failure metrics for abuse patterns.
7. Publish a remediation and key-rotation notice to affected tenants.

## Compliance caveats

- Usage metering is not billing or invoicing.
- Logical tenant isolation is not physical isolation.
- Retention is not a legal records policy.
- There is no built-in data residency guarantee beyond where you deploy the
  database and backups.
- There is no SSO, fine-grained RBAC, mTLS, or per-field encryption.
- The service does not provide a SOC 2/ISO 27001 control set; operate it within
  your own control framework.

See also [SECURITY.md](../SECURITY.md).