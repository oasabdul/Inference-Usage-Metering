# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes |
| Older | No |

This is an initial `0.1.0` release. Security fixes are applied to the latest
release on `main`.

## Reporting a vulnerability

Do not open a public issue containing exploit details, credentials, customer
data, prompts, or completions. Use the hosting repository's private security
advisory feature, or contact the maintainer through the address listed in the
repository profile once published.

Include:

- affected version and deployment mode (SQLite/PostgreSQL, Redis enabled or not);
- a minimal reproduction that does **not** contain real content or keys;
- impact assessment (tenant isolation, authentication, data exposure, DoS);
- any suggested mitigation.

You should receive an acknowledgement within a reasonable period. This is a
community project without a formal SLA.

## Security model

- **Authentication:** API keys are `key_<32 hex>.<secret>`. The server stores only
  an Argon2id hash and compares through the Argon2 library. Unknown key IDs
  perform a dummy verification.
- **Authorization:** scopes are `ingest`, `read`, and `admin`. Admin is the only
  cross-tenant scope. Tenant isolation is enforced in route dependencies and
  again in every query.
- **No content:** the schema, database, logs, exports, and audit records do not
  contain prompts, completions, request bodies, or raw authorization headers.
  The denylist is defence in depth; producers must never send content.
- **Key visibility:** plaintext keys are printed once by `create-key` or the
  admin API response. They cannot be recovered. Revocation is immediate for new
  requests.
- **Transport:** the service does not terminate TLS. Deploy behind a trusted TLS
  reverse proxy or service mesh and restrict administrative access.
- **Rate limiting:** configurable per-key limits use bounded in-memory state or
  optional Redis counters. Redis is never authoritative for authentication.
- **Retention:** usage events are deleted after the configured window; API-key
  and audit records are retained. This is not a legal compliance feature.

## Operational guidance

- Use PostgreSQL with a dedicated least-privilege role in production.
- Put `DATABASE_URL`, `REDIS_URL`, and any proxy credentials in a secret manager
  or restrictive environment files; never commit them.
- Set strong Argon2id parameters. Defaults are memory 64 MiB, time cost 3,
  parallelism 4. Lowering them weakens key-hash resistance.
- Restrict `/metrics`, `/ready`, `/docs`, and `/openapi.json` at the network
  edge if they should not be public.
- Rotate keys by creating a replacement and revoking the old key. Overlap is
  intentional and auditable.
- Back up the database and test restores. Retention deletes are irreversible
  without a backup.
- Monitor `pai_metering_auth_failures_total`, `pai_metering_rate_limit_rejections_total`,
  database errors, and readiness failures.
- Do not describe logical tenant isolation as physical isolation. It is an
  application/database control.

## Known security limitations

- API-key IDs are public identifiers; secrecy is in the secret suffix.
- A compromised database read exposes hashes, tenant usage metadata, and audit
  records. It does not expose prompts/completions because they are never stored.
- Rate limiting is best effort. In-memory limits are per process; Redis outages
  fail closed by default but can be configured to fall back locally.
- The service has no SSO, RBAC beyond the three scopes, mTLS, or built-in TLS.
- Denylisting metadata keys cannot prove that innocuous keys contain no sensitive
  values. Producers remain responsible for sending only operational metadata.
- SQLite has no row-level security and limited concurrent-write support; use
  PostgreSQL for multi-tenant production deployments.