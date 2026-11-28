"""Structured JSON logging with context variables for request correlation."""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import IO, Any

from .version import SERVICE_NAME, __version__

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_id_var: ContextVar[str | None] = ContextVar("tenant_id", default=None)

CONTEXT_FIELDS = (
    "request_id",
    "tenant_id",
    "model",
    "event_id",
    "node_id",
    "error_type",
    "key_id",
    "reason",
    "scope",
    "method",
    "path",
    "status_code",
    "duration_ms",
    "count",
    "rows",
    "format",
    "current_revision",
    "head_revision",
)


def current_request_id() -> str | None:
    return request_id_var.get()


def set_tenant_context(tenant_id: str) -> Token[str | None]:
    return tenant_id_var.set(tenant_id)


def reset_tenant_context(token: Token[str | None]) -> None:
    tenant_id_var.reset(token)


def _utc_timestamp(created: float) -> str:
    return (
        datetime.fromtimestamp(created, UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class JsonFormatter(logging.Formatter):
    """One JSON object per line with a bounded set of contextual fields."""

    def __init__(self, service_name: str = SERVICE_NAME, version: str = __version__) -> None:
        super().__init__()
        self.service_name = service_name
        self.version = version

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _utc_timestamp(record.created),
            "level": record.levelname.lower(),
            "service": self.service_name,
            "version": self.version,
            "message": record.getMessage(),
        }
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        request_id = request_id_var.get()
        if request_id and "request_id" not in payload:
            payload["request_id"] = request_id
        tenant_id = tenant_id_var.get()
        if tenant_id and "tenant_id" not in payload:
            payload["tenant_id"] = tenant_id
        if record.exc_info and record.exc_info[0] is not None:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    """Human-readable development format. Never includes raw request bodies."""

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        super().__init__()
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        timestamp = _utc_timestamp(record.created)
        parts = [
            timestamp,
            record.levelname.lower(),
            self.service_name,
            record.getMessage(),
        ]
        for field in CONTEXT_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                parts.append(f"{field}={value}")
        request_id = request_id_var.get()
        if request_id and not getattr(record, "request_id", None):
            parts.append(f"request_id={request_id}")
        tenant_id = tenant_id_var.get()
        if tenant_id and not getattr(record, "tenant_id", None):
            parts.append(f"tenant_id={tenant_id}")
        if record.exc_info and record.exc_info[0] is not None:
            parts.append(f"error_type={record.exc_info[0].__name__}")
        return " ".join(parts)


def configure_logging(
    *,
    level: str = "info",
    log_format: str = "json",
    service_name: str = SERVICE_NAME,
    version: str = __version__,
    stream: IO[str] | None = None,
) -> None:
    """Configure the root logger once for service or CLI output."""

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    handler = logging.StreamHandler(stream or sys.stdout)
    if log_format == "text":
        handler.setFormatter(TextFormatter(service_name=service_name))
    else:
        handler.setFormatter(JsonFormatter(service_name=service_name, version=version))
    root.addHandler(handler)
    root.setLevel(level.upper())

    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)