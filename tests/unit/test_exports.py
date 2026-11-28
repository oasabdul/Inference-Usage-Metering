from __future__ import annotations

from datetime import UTC, datetime

from inference_usage_metering.exports import export_filename
from inference_usage_metering.models import UsageEvent
from inference_usage_metering.serialization import (
    EXPORT_COLUMNS,
    event_to_dict,
    event_to_export_row,
)
from inference_usage_metering.timeutils import format_datetime


def _event() -> UsageEvent:
    started = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    return UsageEvent(
        event_id="evt_" + "1" * 32,
        request_id="req_" + "2" * 32,
        tenant_id="tenant_acme",
        api_key_id="key_" + "3" * 32,
        model="chat",
        input_tokens=128,
        output_tokens=256,
        total_tokens=384,
        started_at=started,
        completed_at=started,
        duration_ms=2000,
        status="success",
        runtime="vllm",
        gpu_node="gpu-01",
        usage_status="available",
        event_metadata={"route": "chat"},
        received_at=started,
    )


def test_export_header_is_stable() -> None:
    assert EXPORT_COLUMNS == (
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


def test_event_serialisation_never_includes_metadata_in_exports() -> None:
    event = _event()
    detail = event_to_dict(event)
    export = event_to_export_row(event)
    assert detail["metadata"] == {"route": "chat"}
    assert "metadata" not in export
    assert export["started_at"].endswith("Z")
    assert export["tenant_id"] == "tenant_acme"


def test_export_filename_has_format() -> None:
    name = export_filename("json", datetime(2026, 11, 28, 10, 0, tzinfo=UTC))
    assert name == "usage-export-20261128T100000Z.json"


def test_format_datetime_attaches_utc_to_naive_values() -> None:
    assert format_datetime(datetime(2026, 11, 28, 10, 0)) == "2026-11-28T10:00:00.000000Z"