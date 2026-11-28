# Integration Guide

## Contract

Producers send one usage event per completed inference request to:

```text
POST {METERING_URL}/v1/events
POST {METERING_URL}/v1/events/batch
Authorization: Bearer <ingest key>
Content-Type: application/json
```

The event must contain only accounting dimensions and token counts. Never send
prompts, messages, completions, responses, raw inputs/outputs, authorization
headers, or API keys.

The full event schema is in [usage.md](usage.md) and [api.md](api.md).

## Gateway flow

```text
customer request
      │
      ▼
gateway authenticates customer + selects tenant
      │
      ▼
inference runtime → usage object (prompt/completion/total tokens)
      │
      ├── map usage → metering event with stable event_id
      └── response returned to customer
                    │
                    ▼
             POST /v1/events
```

Generate `event_id` once per inference request, before any retry loop. Reuse it
on timeout, 5xx, or queue redelivery. If the gateway restarts and loses the ID,
duplicate suppression is lost; persist the ID with the request record until
delivery is acknowledged.

Recommended producer ordering:

1. Generate `evt_` and `req_` IDs.
2. Record start time.
3. Call the model.
4. Read the upstream usage object. Do not estimate missing values.
5. Build the event and send it with a bounded retry/backoff loop.
6. Treat `200`/`201` as success, `409` as a defect, `429` with `Retry-After`,
   and `5xx`/network errors as retryable with the same `event_id`.

Do not block the customer response on metering delivery. Queue events durably
and deliver asynchronously where possible.

## Mapping upstream usage

| Upstream | Metering field |
|---|---|
| `usage.prompt_tokens` | `input_tokens` |
| `usage.completion_tokens` | `output_tokens` |
| `usage.total_tokens` | `total_tokens` |
| request start/completion | `started_at`, `completed_at` |
| wall duration | `duration_ms` |
| request outcome | `status` |
| model alias | `model` |
| runtime/engine | `runtime` |
| node identity | `gpu_node` |
| usage availability | `usage_status` |

If the upstream usage object is absent or incomplete:

- all unknown → `usage_status: "unavailable"`, all three token fields `null`;
- some unknown → `usage_status: "partial"`, known fields set, unknown fields
  `null`;
- all known → `usage_status: "available"`, all three set.

Never convert a missing usage object to zeros. The service aggregates
successful-only tokens and reports coverage so missing usage remains visible.

### Status mapping

| Upstream outcome | Metering `status` |
|---|---|
| Normal completion | `success` |
| Upstream/provider error after generation attempted | `failed` |
| Client disconnect or cancellation | `cancelled` |
| Streamed/truncated or otherwise incomplete generation | `partial` |

`usage_status` is independent of request status. A failed request can have
complete token usage; a success can have unavailable usage.

### Duration

Set `duration_ms` from a monotonic timer where possible. The schema warns when
it differs from `completed_at - started_at` by more than 5 seconds. Timestamps
must be timezone-aware; use UTC.

## Tenant and key design

Two common patterns:

### One ingest key per tenant

- Provision `tenant_acme` an ingest key in metering.
- Gateway selects the tenant from its own auth layer.
- Send `tenant_id` matching that tenant (or omit it; the key resolves it).
- Omit `api_key_id`; the metering ingest key becomes the attribution key.
- This is simple and strongly isolated. Usage by customer API key is not
  separately attributable unless you use the next pattern.

### Shared gateway ingest key plus customer key IDs

- Provision a metering `ingest` key for the gateway service.
- Register each customer's attribution key record in metering (`read`/`ingest`),
  or use a stable key ID already known to metering.
- Send the customer's `api_key_id`; it must exist and belong to the same tenant.
- Admin-scoped ingest can write across tenants; if it omits `api_key_id`, the
  admin key itself is recorded as attribution. Use sparingly.

A shared ingest key across tenants would let one compromised component write to
multiple tenants. Prefer per-tenant keys.

The gateway's customer API key is **not** the metering ingest key. Do not send
the customer credential to metering. Metering keys are service credentials.

## Python producer example

A runnable example is provided at [`examples/emit_usage.py`](../examples/emit_usage.py).
Minimal integration:

```python
import os
import secrets
from datetime import UTC, datetime, timedelta

import httpx

METERING_URL = os.environ["METERING_URL"].rstrip("/")
METERING_KEY = os.environ["METERING_INGEST_KEY"]


def emit_usage(
    *,
    tenant_id: str,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None,
    status: str = "success",
) -> None:
    if input_tokens is None and output_tokens is None and total_tokens is None:
        usage_status = "unavailable"
    elif None in (input_tokens, output_tokens, total_tokens):
        usage_status = "partial"
    else:
        usage_status = "available"

    now = datetime.now(UTC)
    event = {
        "event_id": "evt_" + secrets.token_hex(16),
        "request_id": "req_" + secrets.token_hex(16),
        "tenant_id": tenant_id,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "started_at": (now - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "completed_at": now.isoformat().replace("+00:00", "Z"),
        "duration_ms": 2000,
        "status": status,
        "usage_status": usage_status,
        "metadata": {"route": "chat"},
    }
    response = httpx.post(
        f"{METERING_URL}/v1/events",
        json=event,
        headers={"Authorization": f"Bearer {METERING_KEY}"},
        timeout=10,
    )
    response.raise_for_status()
```

Adapt this into your post-call hook. In an async gateway, use `httpx.AsyncClient`
and a durable queue; do not hold the response open for metering.

## LiteLLM / OpenAI-compatible proxies

LiteLLM emits an OpenAI-style usage object. A post-call success hook can map:

```python
usage = response.usage
emit_event(
    input_tokens=usage.prompt_tokens,
    output_tokens=usage.completion_tokens,
    total_tokens=usage.total_tokens,
    status="success",
)
```

For streamed responses, usage may arrive only in the final chunk. For failures,
`usage` may be absent; emit `usage_status="unavailable"` with null tokens after
the attempt completes. Never include `messages`, `prompt`, or response content in
the metering payload.

This repository does **not** ship a LiteLLM plugin or import LiteLLM. The hook is
a small adapter in your gateway process; keeping it out of this package avoids a
hard dependency on a particular proxy.

## Batch vs single

- Use single events for low/medium throughput and simplest retry semantics.
- Use batches for high throughput. Batch size is bounded server-side.
- Non-atomic batches are appropriate for independent events and partial success.
- Atomic batches simplify all-or-nothing queue acknowledgement at the cost of
  rejecting the whole batch for one bad item.
- Duplicates within a batch are reported per item.

## Retries and backoff

| Response | Action |
|---|---|
| `200 duplicate:true` | Success; do not resend |
| `201` | Success |
| `409 event_id_conflict` | Do not retry; alert on a producer bug |
| `422` | Fix payload/config; do not retry unchanged |
| `401` | Key invalid/expired/revoked; refresh or alert |
| `403` | Wrong scope/tenant; fix configuration |
| `413` | Reduce body; body limit is documented |
| `429` | Honour `Retry-After`; exponential backoff with jitter |
| `503 database_unavailable` | Retry with the same event ID |
| `503 rate_limit_unavailable` | Redis unavailable and fail-closed; retry or fix Redis |
| `5xx` | Retry with the same event ID and backoff |

Bound retries, persist failures, and monitor the dead-letter path. A retry must
never generate a new `event_id` for the same request.

## Tenant identifiers across the collection

Shared conventions:

```text
tenant_<lowercase slug>
key_<32 lowercase hex>
evt_<32 lowercase hex>
req_<32 lowercase hex>
model = runtime alias or <publisher>/<model>@<revision> for catalogue references
```

If `inference-security` owns tenant/key administration, keep the same tenant slug
and key record IDs in metering. Metering's local `api_keys` still controls what
can call metering; integrating an external authentication service is not built
in for 0.1.0. Do not forward raw customer keys to metering.

## Prometheus and Grafana

Scrape `GET /metrics`. Suggested panels/alerts:

- ingest result rate (`pai_metering_events_total` by result);
- batch item outcomes;
- auth failures by reason;
- rate-limit rejections;
- export rows/rate;
- retention deletions/runs;
- HTTP 5xx rate and latency;
- `/ready` failures (blackbox or Kubernetes readiness).

Alert on sustained `invalid`, `event_id_conflict`, `database_unavailable`, and
`auth_failures{reason="unknown_key"}` spikes. Do not build alerts that label by
tenant; labels are intentionally bounded.

## Verification

Use the offline demo before wiring a gateway:

```bash
uv run usage-metering demo
```

Then smoke-test with one synthetic request:

```bash
METERING_URL=http://127.0.0.1:8081 METERING_API_KEY=key_... \
  uv run python examples/emit_usage.py \
  --tenant tenant_acme --model chat --input-tokens 10 --output-tokens 20 --total-tokens 30 \
  --dry-run
```

Remove `--dry-run` to deliver it. Confirm duplicate suppression by running the
same tool with `--dry-run` and then posting the printed payload twice, or by
re-sending a known event through your retry path.

## Anti-patterns

- Sending prompts/completions inside metadata under benign key names.
- Sending `0` tokens when upstream usage is absent.
- Generating a new event ID on retry.
- Using a customer API key as the metering ingest key.
- Blocking customer responses on metering calls.
- Retrying `409` forever.
- Treating metering counts as billing invoices without a reconciliation and
  pricing layer.
- Scraping raw URLs or tenant IDs as metric labels.
- Running retention without dry runs, backups, or legal review.