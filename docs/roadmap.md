# Roadmap

This is an honest, unordered list of near-term improvements, not a release
commitment. Priorities depend on operational feedback. Use the feature request
form to argue for one, or open a focused pull request.

The current release is deliberately small: one event schema, one storage model,
tenant-scoped reads, streaming exports, and bounded retention. Improvements
should preserve the no-content design and the rule that missing usage stays
`NULL`.

## Near term

### Key rotation with an overlap window

Today a key can be created and revoked but not rotated in place. Operators must
create a replacement, migrate clients, then revoke the old key. That is safe but
manual and easy to get wrong during an incident.

A rotation command would create a replacement for the same tenant and scope with
a short, configurable overlap, record both key IDs in the audit trail, and make
the old key's revocation deadline explicit. It must never reveal or recover the
old secret.

### Retention single-run coordination

Retention is safe to run concurrently because each batch deletes eligible rows,
but concurrent schedulers duplicate work and audit records. A PostgreSQL advisory
lock (with a no-op or file-lock fallback for SQLite) would let operators run the
same schedule on several replicas without redundant scans.

The lock must not block normal ingestion, must time out rather than hang, and
must leave a clear audit record when a run is skipped.

### Ingestion lag visibility

`received_at - started_at` is the practical signal for producer backlog, but it
is only documented, not measured. A bounded histogram or summary metric in
`/metrics` would make late and backfilled traffic visible before retention
windows become unsafe.

Labels must stay bounded (no tenant, key, model, or node values). The metric
should be optional if it proves noisy in large deployments.

### Export progress and cancellation

Exports stream and are row-limited, but a long export has no resumable cursor and
no server-side cancellation signal beyond disconnecting. A stable cursor based on
`(started_at, event_id)` would allow resumable pulls for large accounting jobs.

This needs careful compatibility work: the CSV header and JSON envelope are
public contracts, and row ordering must stay deterministic.

### Repository-wide formatting enforcement

Ruff lint and type checks are enforced in CI; Ruff formatting is available through
pre-commit on staged files but is not yet enforced repository-wide. A single
format-only change, followed by a CI format check, would remove style drift
without mixing reformatting into behavioural commits.

## Later

- PostgreSQL integration coverage for more failure modes: pool exhaustion,
  advisory-lock contention, and migration verification against a database with
  unexpected extra revisions.
- An operator command that reports schema revision, row counts, oldest/newest
  event timestamps, and retention eligibility without deleting anything.
- Documented, tested examples for additional producers (LiteLLM hooks, vLLM
  metrics adapters, and queue workers) using synthetic token counts only.
- Optional structured audit export for organisations that must archive key and
  retention history outside the service.
- A small compatibility policy for event schema additions, including how clients
  should treat unknown future fields.

## Explicitly out of scope

- Storing prompts, completions, request bodies, or raw credentials.
- Estimating, interpolating, or fabricating missing token usage.
- Billing, pricing, invoicing, tax, or payment processing.
- Per-request content moderation or prompt logging.
- A general-purpose analytics warehouse or BI layer.

## How to propose work

Open a feature request with the problem, the smallest acceptable change, and any
schema or API compatibility impact. Proposals that require content retention or
invented usage will be closed. See [CONTRIBUTING.md](../CONTRIBUTING.md) and
[docs/faq.md](faq.md).
