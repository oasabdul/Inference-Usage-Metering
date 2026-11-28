"""Event schema validation with defence-in-depth content denial.

Prompts, completions, and credentials are not part of the event schema. The
denylist is applied to raw top-level keys and recursively to metadata before
Pydantic validation, and error messages never echo submitted values.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import IngestionSettings
from .ids import (
    KEY_ID_RE,
    REQUEST_ID_RE,
    TENANT_ID_RE,
    is_valid_event_id,
)

BASE_DENIED_KEYS = frozenset(
    {
        "prompt",
        "prompts",
        "system_prompt",
        "messages",
        "completion",
        "completions",
        "response",
        "responses",
        "input",
        "output",
        "authorization",
        "api_key",
        "apikey",
        "prompt_text",
        "completion_text",
        "request_body",
        "response_body",
    }
)

ALLOWED_EVENT_FIELDS = {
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
    "metadata",
}


def normalize_key(name: str) -> str:
    return name.strip().lower().replace("-", "_").replace(" ", "_")


def _normalized_denied(settings: IngestionSettings) -> frozenset[str]:
    return BASE_DENIED_KEYS | {normalize_key(key) for key in settings.denied_metadata_keys}


@dataclass
class EventValidationFailure(Exception):
    code: str
    message: str
    details: list[dict[str, Any]]

    def __str__(self) -> str:
        return self.message


def _failure(code: str, message: str, loc: str = "$") -> EventValidationFailure:
    return EventValidationFailure(code=code, message=message, details=[{"loc": loc, "msg": message}])


def _check_denylist(value: Any, denied: frozenset[str], path: str = "$") -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            key_text = str(key)
            location = f"{path}.{key_text}"
            normalized = normalize_key(key_text)
            if normalized in denied:
                raise _failure(
                    "forbidden_field",
                    f"Field '{location}' is not allowed. Prompts, completions, request "
                    "bodies, and credentials must never be sent to this service.",
                    location,
                )
            _check_denylist(nested, denied, location)
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _check_denylist(nested, denied, f"{path}[{index}]")


def _check_unknown_top_level(raw: dict[str, Any]) -> None:
    unknown = sorted(set(raw) - ALLOWED_EVENT_FIELDS)
    if unknown:
        names = ", ".join(unknown)
        raise _failure(
            "unknown_field",
            f"Unknown event field(s): {names}",
            unknown[0],
        )


def _validate_timestamp(value: Any, field_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field_name} must be an RFC 3339 timestamp") from exc
    else:
        raise ValueError(f"{field_name} must be an RFC 3339 timestamp string")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a UTC offset")
    return parsed.astimezone(UTC)


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    event_id: str
    request_id: str | None = None
    tenant_id: str | None = None
    api_key_id: str | None = None
    model: str = Field(min_length=1, max_length=200)
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    started_at: datetime
    completed_at: datetime
    duration_ms: int | None = None
    status: Literal["success", "failed", "cancelled", "partial"]
    runtime: str | None = Field(default=None, max_length=64)
    gpu_node: str | None = Field(default=None, max_length=128)
    usage_status: Literal["available", "unavailable", "partial"]
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_id")
    @classmethod
    def _event_id(cls, value: str) -> str:
        if not is_valid_event_id(value):
            raise ValueError("event_id must match evt_<32 lowercase hex>")
        return value

    @field_validator("request_id")
    @classmethod
    def _request_id(cls, value: str | None) -> str | None:
        if value is not None and not REQUEST_ID_RE.fullmatch(value):
            raise ValueError("request_id must match req_<32 lowercase hex>")
        return value

    @field_validator("tenant_id")
    @classmethod
    def _tenant_id(cls, value: str | None) -> str | None:
        if value is not None and not TENANT_ID_RE.fullmatch(value):
            raise ValueError(
                "tenant_id must match tenant_<lowercase slug> "
                "(^tenant_[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$)"
            )
        return value

    @field_validator("api_key_id")
    @classmethod
    def _api_key_id(cls, value: str | None) -> str | None:
        if value is not None and not KEY_ID_RE.fullmatch(value):
            raise ValueError("api_key_id must match key_<32 lowercase hex>")
        return value

    @field_validator("started_at", "completed_at", mode="before")
    @classmethod
    def _timestamps(cls, value: Any, info: Any) -> datetime:
        return _validate_timestamp(value, info.field_name)

    @field_validator("model", "runtime", "gpu_node")
    @classmethod
    def _text_fields(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("text fields must not be blank")
        if any(ord(character) < 32 or ord(character) == 127 for character in stripped):
            raise ValueError("text fields must not contain control characters")
        return stripped

    @field_validator("input_tokens", "output_tokens", "total_tokens", "duration_ms", mode="before")
    @classmethod
    def _integers(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("token counts and duration must be integers or null")
        if value < 0:
            raise ValueError("token counts and duration must be non-negative")
        return value

    @model_validator(mode="after")
    def _semantic_rules(self) -> EventIn:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must be greater than or equal to started_at")

        token_values = (self.input_tokens, self.output_tokens, self.total_tokens)
        if self.usage_status == "available":
            if any(value is None for value in token_values):
                raise ValueError(
                    "usage_status=available requires input_tokens, output_tokens, and total_tokens"
                )
        elif self.usage_status == "unavailable":
            if any(value is not None for value in token_values):
                raise ValueError("usage_status=unavailable requires all token fields to be null")
        elif self.usage_status == "partial" and all(value is None for value in token_values):
            raise ValueError("usage_status=partial requires at least one known token field")
        return self


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[Any]
    atomic: bool | None = None


class KeyCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    scope: Literal["ingest", "read", "admin"]
    expires_at: datetime | None = None
    label: str | None = Field(default=None, max_length=128)

    @field_validator("tenant_id")
    @classmethod
    def _tenant(cls, value: str) -> str:
        if not TENANT_ID_RE.fullmatch(value):
            raise ValueError(
                "tenant_id must match tenant_<lowercase slug> "
                "(^tenant_[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$)"
            )
        return value

    @field_validator("expires_at", mode="before")
    @classmethod
    def _expires(cls, value: Any) -> datetime | None:
        if value is None:
            return None
        return _validate_timestamp(value, "expires_at")

    @field_validator("label")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if any(ord(character) < 32 for character in value):
            raise ValueError("label must not contain control characters")
        return value


class RetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int | None = Field(default=None, ge=1, le=3650)
    batch_size: int | None = Field(default=None, ge=1, le=10_000)
    dry_run: bool = False


@dataclass(frozen=True)
class ValidatedEvent:
    event: EventIn
    warnings: list[dict[str, str]]


def _pydantic_details(exc: ValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for error in exc.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in error.get("loc", ()))
        details.append(
            {
                "loc": location or "$",
                "msg": str(error.get("msg", "invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return details


def validate_event_payload(raw: Any, settings: IngestionSettings) -> ValidatedEvent:
    if not isinstance(raw, dict):
        raise _failure("invalid_event", "Each event must be a JSON object")

    denied = _normalized_denied(settings)
    _check_denylist(raw, denied)
    _check_unknown_top_level(raw)

    try:
        event = EventIn.model_validate(raw)
    except ValidationError as exc:
        details = _pydantic_details(exc)
        summary = details[0]["msg"] if details else "invalid event"
        raise EventValidationFailure(
            code="invalid_event",
            message=f"Event validation failed: {summary}",
            details=details,
        ) from exc

    try:
        metadata_json = json.dumps(
            event.metadata,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise _failure(
            "metadata_not_json",
            "metadata must contain only JSON-serialisable values",
            "metadata",
        ) from exc
    if len(metadata_json) > settings.max_metadata_bytes:
        raise _failure(
            "metadata_too_large",
            f"metadata exceeds the {settings.max_metadata_bytes} byte limit",
            "metadata",
        )

    warnings: list[dict[str, str]] = []
    if event.duration_ms is not None:
        measured_ms = int((event.completed_at - event.started_at).total_seconds() * 1000)
        difference = abs(measured_ms - event.duration_ms)
        if difference > settings.duration_mismatch_warning_ms:
            warnings.append(
                {
                    "code": "duration_mismatch",
                    "message": (
                        "duration_ms differs from completed_at - started_at by "
                        f"{difference} ms"
                    ),
                }
            )

    if (
        event.input_tokens is not None
        and event.output_tokens is not None
        and event.total_tokens is not None
        and event.total_tokens != event.input_tokens + event.output_tokens
    ):
        warnings.append(
            {
                "code": "total_tokens_mismatch",
                "message": "total_tokens does not equal input_tokens + output_tokens",
            }
        )

    return ValidatedEvent(event=event, warnings=warnings)