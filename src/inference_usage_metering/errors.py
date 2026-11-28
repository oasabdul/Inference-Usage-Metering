"""API errors and the shared JSON error envelope."""

from __future__ import annotations

from typing import Any

from .ids import new_request_id
from .logging_setup import current_request_id


class APIError(Exception):
    """An error that is safe to return to an API client."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        error_type: str = "invalid_request_error",
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.error_type = error_type
        self.details = details or []
        self.headers = headers or {}


def error_payload(
    *,
    code: str,
    message: str,
    error_type: str = "invalid_request_error",
    details: list[dict[str, Any]] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "type": error_type,
        "code": code,
        "message": message,
        "request_id": request_id or current_request_id() or new_request_id(),
    }
    if details:
        error["details"] = details
    return {"error": error}