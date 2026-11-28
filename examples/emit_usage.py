#!/usr/bin/env python3
"""Emit one usage event from a gateway/runtime hook.

This is a producer-side example, not part of the installed package. It never
sends prompts, messages, completions, responses, raw inputs/outputs, or API
keys. Token counts come from the upstream usage object; when absent they stay
null rather than being invented.

Usage:
    METERING_API_KEY=key_... python examples/emit_usage.py \
        --tenant tenant_acme --model chat --input-tokens 128 --output-tokens 256
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import time
import urllib.request
from datetime import UTC, datetime, timedelta

METERING_URL = os.environ.get("METERING_URL", "http://127.0.0.1:8081").rstrip("/")
API_KEY = os.environ.get("METERING_API_KEY", "")
TENANT = os.environ.get("PAI_TENANT_ID", "tenant_acme")
MODEL = os.environ.get("PAI_MODEL_ID", "chat")


def _rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", default=TENANT)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--input-tokens", type=int)
    parser.add_argument("--output-tokens", type=int)
    parser.add_argument("--total-tokens", type=int)
    parser.add_argument("--status", default="success", choices=["success", "failed", "cancelled", "partial"])
    parser.add_argument("--runtime", default="vllm")
    parser.add_argument("--gpu-node", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    tokens = [args.input_tokens, args.output_tokens, args.total_tokens]
    known = [token for token in tokens if token is not None]
    if known and any(token < 0 for token in known):
        parser.error("token counts must be non-negative")
    if len(known) == 0:
        usage_status = "unavailable"
    elif len(known) < 3:
        usage_status = "partial"
    else:
        usage_status = "available"

    started = datetime.now(UTC)
    completed = started + timedelta(milliseconds=1200)
    event = {
        "event_id": "evt_" + secrets.token_hex(16),
        "request_id": "req_" + secrets.token_hex(16),
        "tenant_id": args.tenant,
        "model": args.model,
        "input_tokens": args.input_tokens,
        "output_tokens": args.output_tokens,
        "total_tokens": args.total_tokens,
        "started_at": _rfc3339(started),
        "completed_at": _rfc3339(completed),
        "duration_ms": 1200,
        "status": args.status,
        "runtime": args.runtime,
        "gpu_node": args.gpu_node,
        "usage_status": usage_status,
        "metadata": {"source": "examples/emit_usage.py"},
    }

    if args.dry_run:
        print(json.dumps(event, indent=2))
        return 0

    if not API_KEY:
        parser.error("METERING_API_KEY is required unless --dry-run is used")

    request = urllib.request.Request(
        f"{METERING_URL}/v1/events",
        data=json.dumps(event).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    # Reusing the same event payload and event_id is safe on retries.
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                print(response.status, response.read().decode("utf-8"))
                return 0 if response.status in {200, 201} else 1
        except Exception as exc:
            if attempt == 3:
                raise SystemExit(f"metering delivery failed: {type(exc).__name__}") from exc
            time.sleep(0.5 * (2**attempt))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())