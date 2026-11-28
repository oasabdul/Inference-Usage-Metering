"""ASGI middleware for request context, body limits, and metrics."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from . import metrics
from .errors import error_payload
from .ids import REQUEST_ID_RE, new_request_id
from .logging_setup import request_id_var, tenant_id_var

logger = logging.getLogger(__name__)


def _path_label(scope: dict[str, Any]) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return "unmatched"


class RequestContextMiddleware:
    """Attach a request ID and emit one bounded structured access log entry."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        supplied = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = supplied if REQUEST_ID_RE.fullmatch(supplied) else new_request_id()
        request_token = request_id_var.set(request_id)
        tenant_token = tenant_id_var.set(None)
        started = time.perf_counter()
        status_holder = {"status": 500}
        failed: str | None = None

        async def send_with_request_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(message["status"])
                raw_headers = list(message.get("headers", []))
                raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            failed = type(exc).__name__
            logger.error(
                "request failed with an unhandled exception",
                extra={"error_type": failed, "method": scope.get("method"), "path": _path_label(scope)},
            )
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            method = str(scope.get("method", ""))
            path = _path_label(scope)
            if failed is None:
                level = logging.DEBUG if path == "/metrics" else logging.INFO
                logger.log(
                    level,
                    "request completed",
                    extra={
                        "method": method,
                        "path": path,
                        "status_code": status_holder["status"],
                        "duration_ms": duration_ms,
                    },
                )
            request_id_var.reset(request_token)
            tenant_id_var.reset(tenant_token)


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Reject bodies larger than the configured maximum, including chunked bodies."""

    def __init__(self, app: Any, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def _send_too_large(self, send: Any) -> None:
        payload = error_payload(
            code="request_too_large",
            message=f"Request body exceeds the {self.max_body_bytes} byte limit.",
        )
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        declared = headers.get(b"content-length")
        if declared:
            try:
                if int(declared) > self.max_body_bytes:
                    await self._send_too_large(send)
                    return
            except ValueError:
                pass

        received = 0
        response_started = False

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received += len(body)
                if received > self.max_body_bytes:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
            await self._send_too_large(send)


class MetricsMiddleware:
    """Record bounded-label HTTP request metrics."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", ""))
        started = time.perf_counter()
        status_holder = {"status": 500}
        metrics.HTTP_IN_FLIGHT.inc()

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            metrics.HTTP_IN_FLIGHT.dec()
            duration = time.perf_counter() - started
            path = _path_label(scope)
            if path != "/metrics":
                metrics.HTTP_REQUESTS.labels(
                    method=method, path=path, status=str(status_holder["status"])
                ).inc()
                metrics.HTTP_DURATION.labels(method=method, path=path).observe(duration)