#!/usr/bin/env bash
# Send a sample usage event. Token counts are illustrative, not measurements.
set -euo pipefail

: "${METERING_URL:=http://127.0.0.1:8081}"
: "${METERING_API_KEY:?set METERING_API_KEY to an ingest-scoped key}"

curl -fsS -X POST "${METERING_URL}/v1/events" \
  -H "Authorization: Bearer ${METERING_API_KEY}" \
  -H "Content-Type: application/json" \
  --data-binary @- <<'JSON'
{
  "event_id": "evt_00000000000000000000000000000010",
  "request_id": "req_00000000000000000000000000000010",
  "tenant_id": "tenant_acme",
  "model": "chat",
  "input_tokens": 128,
  "output_tokens": 256,
  "total_tokens": 384,
  "started_at": "2026-11-28T10:00:00Z",
  "completed_at": "2026-11-28T10:00:02Z",
  "duration_ms": 2000,
  "status": "success",
  "runtime": "vllm",
  "gpu_node": "gpu-01",
  "usage_status": "available",
  "metadata": {"route": "chat-completions"}
}
JSON