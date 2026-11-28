from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from inference_usage_metering.config import AppConfig, IngestionSettings
from inference_usage_metering.ids import new_event_id
from inference_usage_metering.schemas import (
    EventIn,
    EventValidationFailure,
    validate_event_payload,
)


def _payload(**overrides: Any) -> dict[str, Any]:
    started = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)
    completed = started + timedelta(seconds=2)
    payload: dict[str, Any] = {
        "event_id": new_event_id(),
        "request_id": None,
        "tenant_id": "tenant_acme",
        "api_key_id": None,
        "model": "chat",
        "input_tokens": 128,
        "output_tokens": 256,
        "total_tokens": 384,
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "completed_at": completed.isoformat().replace("+00:00", "Z"),
        "duration_ms": 2000,
        "status": "success",
        "runtime": "vllm",
        "gpu_node": "gpu-01",
        "usage_status": "available",
        "metadata": {"route": "chat"},
    }
    payload.update(overrides)
    return payload


def test_valid_event_has_no_warnings(settings: AppConfig) -> None:
    result = validate_event_payload(_payload(), settings.ingestion)
    assert isinstance(result.event, EventIn)
    assert result.event.total_tokens == 384
    assert result.warnings == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("event_id", "evt_not-hex", "event_id"),
        ("request_id", "req_bad", "request_id"),
        ("tenant_id", "acme", "tenant_id"),
        ("api_key_id", "key_bad", "api_key_id"),
        ("status", "unknown", "status"),
        ("usage_status", "guessed", "usage_status"),
    ],
)
def test_identifier_and_enum_validation(
    settings: AppConfig, field: str, value: str, message: str
) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(_payload(**{field: value}), settings.ingestion)
    assert excinfo.value.code == "invalid_event"
    assert message in excinfo.value.message or any(
        detail["loc"].startswith(field) for detail in excinfo.value.details
    )


def test_unknown_top_level_field_rejected(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(_payload(surprise="value"), settings.ingestion)
    assert excinfo.value.code == "unknown_field"
    assert "surprise" in excinfo.value.message


def test_prompt_is_rejected_without_echoing_value(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(
            _payload(prompt="TOP SECRET PROMPT"), settings.ingestion
        )
    assert excinfo.value.code == "forbidden_field"
    assert "TOP SECRET" not in str(excinfo.value)
    assert "prompt" in excinfo.value.message


def test_nested_denylist_is_case_and_separator_insensitive(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(
            _payload(metadata={"Conversation": [{"Messages": ["secret"]}]}),
            settings.ingestion,
        )
    assert excinfo.value.code == "forbidden_field"
    assert "Messages" in excinfo.value.message

    with pytest.raises(EventValidationFailure):
        validate_event_payload(
            _payload(metadata={"response-body": "secret"}), settings.ingestion
        )


def test_custom_denylist_is_applied(settings: AppConfig) -> None:
    custom = settings.ingestion.model_copy(
        update={"denied_metadata_keys": ["customer_note"]}
    )
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(
            _payload(metadata={"customer_note": "private"}), custom
        )
    assert excinfo.value.code == "forbidden_field"


def test_metadata_size_limit(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(
            _payload(metadata={"blob": "x" * 600}), settings.ingestion
        )
    assert excinfo.value.code == "metadata_too_large"


def test_non_json_metadata_rejected(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure) as excinfo:
        validate_event_payload(
            _payload(metadata={"value": float("nan")}), settings.ingestion
        )
    assert excinfo.value.code == "metadata_not_json"


def test_available_usage_requires_all_token_fields(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure, match="requires input_tokens"):
        validate_event_payload(
            _payload(output_tokens=None, total_tokens=None), settings.ingestion
        )


def test_unavailable_usage_must_not_include_tokens(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure, match="requires all token fields to be null"):
        validate_event_payload(
            _payload(usage_status="unavailable", status="cancelled"),
            settings.ingestion,
        )


def test_partial_usage_requires_one_known_token(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure, match="at least one known token"):
        validate_event_payload(
            _payload(
                usage_status="partial",
                status="partial",
                input_tokens=None,
                output_tokens=None,
                total_tokens=None,
            ),
            settings.ingestion,
        )


def test_partial_usage_keeps_unknown_fields_null(settings: AppConfig) -> None:
    result = validate_event_payload(
        _payload(
            usage_status="partial",
            status="partial",
            input_tokens=50,
            output_tokens=None,
            total_tokens=None,
        ),
        settings.ingestion,
    )
    assert result.event.input_tokens == 50
    assert result.event.output_tokens is None
    assert result.event.total_tokens is None


def test_negative_or_non_integer_tokens_rejected(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure, match="non-negative"):
        validate_event_payload(_payload(input_tokens=-1), settings.ingestion)
    with pytest.raises(EventValidationFailure, match="integers"):
        validate_event_payload(_payload(input_tokens="128"), settings.ingestion)
    with pytest.raises(EventValidationFailure):
        validate_event_payload(_payload(input_tokens=True), settings.ingestion)


def test_completed_before_started_rejected(settings: AppConfig) -> None:
    payload = _payload()
    payload["completed_at"] = datetime(2026, 11, 28, 9, 0, 0, tzinfo=UTC).isoformat().replace(
        "+00:00", "Z"
    )
    with pytest.raises(EventValidationFailure, match="completed_at"):
        validate_event_payload(payload, settings.ingestion)


def test_naive_timestamp_rejected(settings: AppConfig) -> None:
    with pytest.raises(EventValidationFailure, match="UTC offset"):
        validate_event_payload(
            _payload(started_at="2026-11-28T10:00:00"), settings.ingestion
        )


def test_duration_mismatch_warns(settings: AppConfig) -> None:
    payload = _payload()
    payload["completed_at"] = "2026-11-28T10:00:10Z"
    payload["duration_ms"] = 1000
    result = validate_event_payload(payload, settings.ingestion)
    assert result.warnings[0]["code"] == "duration_mismatch"


def test_total_mismatch_warns(settings: AppConfig) -> None:
    result = validate_event_payload(_payload(total_tokens=999), settings.ingestion)
    assert any(item["code"] == "total_tokens_mismatch" for item in result.warnings)


def test_missing_usage_is_accepted_as_null(settings: AppConfig) -> None:
    result = validate_event_payload(
        _payload(
            usage_status="unavailable",
            status="failed",
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
        ),
        settings.ingestion,
    )
    assert result.event.input_tokens is None


def test_empty_custom_ingestion_settings(settings: AppConfig) -> None:
    ingestion = IngestionSettings(denied_metadata_keys=["internal_note"])
    with pytest.raises(EventValidationFailure):
        validate_event_payload(
            _payload(metadata={"internal_note": "x"}), ingestion
        )