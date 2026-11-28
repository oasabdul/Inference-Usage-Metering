"""Stable serialisation for event retrieval and exports."""

from __future__ import annotations

from typing import Any

from .models import UsageEvent
from .timeutils import format_datetime

EXPORT_COLUMNS: tuple[str, ...] = (
    "event_id",
    "request_id",
    "tenant_id",
    "api_key_id",
    "model",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "started_at",
    "completed_at",
    "duration_ms",
    "status",
    "runtime",
    "gpu_node",
    "usage_status",
    "received_at",
)


def event_to_dict(event: UsageEvent, *, include_metadata: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_id": event.event_id,
        "request_id": event.request_id,
        "tenant_id": event.tenant_id,
        "api_key_id": event.api_key_id,
        "model": event.model,
        "input_tokens": event.input_tokens,
        "output_tokens": event.output_tokens,
        "total_tokens": event.total_tokens,
        "started_at": format_datetime(event.started_at),
        "completed_at": format_datetime(event.completed_at),
        "duration_ms": event.duration_ms,
        "status": event.status,
        "runtime": event.runtime,
        "gpu_node": event.gpu_node,
        "usage_status": event.usage_status,
        "received_at": format_datetime(event.received_at),
    }
    if include_metadata:
        payload["metadata"] = event.event_metadata
    return payload


def event_to_export_row(event: UsageEvent) -> dict[str, Any]:
    return event_to_dict(event, include_metadata=False)