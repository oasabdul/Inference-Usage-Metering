"""Bounded in-memory rate limiting with an optional Redis backend.

The database is always authoritative for API-key validity. Redis, when enabled,
holds only short-lived rate-limit counters and is never an auth cache.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Protocol

from fastapi import Depends, Request, Response

from . import metrics
from .auth import Principal, require_scope
from .config import AppConfig, RateLimitSettings
from .errors import APIError

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60.0


class RateLimitBackendError(RuntimeError):
    """The configured distributed rate-limit backend is unavailable."""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_after_seconds: float


class RateLimiter(Protocol):
    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision: ...

    def close(self) -> None: ...


class DisabledRateLimiter:
    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision:
        return RateLimitDecision(
            allowed=True,
            limit=limit,
            remaining=limit,
            reset_after_seconds=window_seconds,
        )

    def close(self) -> None:
        return None


@dataclass
class _Bucket:
    timestamps: deque[float]
    last_seen: float


class MemoryRateLimiter:
    """Thread-safe sliding-window limiter with a hard bucket-count bound."""

    def __init__(
        self,
        *,
        max_buckets: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_buckets = max_buckets
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}

    def _evict_if_needed(self) -> None:
        while len(self._buckets) > self._max_buckets:
            oldest_key = min(self._buckets, key=lambda item: self._buckets[item].last_seen)
            del self._buckets[oldest_key]

    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision:
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(timestamps=deque(), last_seen=now)
                self._buckets[key] = bucket
                self._evict_if_needed()
            bucket.last_seen = now
            while bucket.timestamps and bucket.timestamps[0] <= cutoff:
                bucket.timestamps.popleft()

            if len(bucket.timestamps) >= limit:
                reset_after = max(0.001, window_seconds - (now - bucket.timestamps[0]))
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    reset_after_seconds=reset_after,
                )

            bucket.timestamps.append(now)
            remaining = max(0, limit - len(bucket.timestamps))
            reset_after = (
                max(0.001, window_seconds - (now - bucket.timestamps[0]))
                if bucket.timestamps
                else window_seconds
            )
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=remaining,
                reset_after_seconds=reset_after,
            )

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def close(self) -> None:
        self.reset()


class RedisRateLimiter:
    """Fixed-window Redis counter. Redis is optional and never authoritative."""

    def __init__(self, *, url: str, socket_timeout_seconds: float, prefix: str) -> None:
        self._prefix = prefix
        self._client: object | None = None
        self._error: str | None = None
        try:
            import redis
        except ImportError:
            self._error = "redis package is not installed"
            return
        try:
            self._client = redis.Redis.from_url(
                url,
                socket_timeout=socket_timeout_seconds,
                socket_connect_timeout=socket_timeout_seconds,
                decode_responses=True,
            )
        except Exception as exc:  # pragma: no cover - exercised with fakes
            self._error = type(exc).__name__

    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision:
        if self._client is None or self._error is not None:
            raise RateLimitBackendError(self._error or "redis client unavailable")
        try:
            now = time.time()
            window_id = int(now // window_seconds)
            redis_key = f"{self._prefix}:{window_id}:{key}"
            count = int(self._client.incr(redis_key))  # type: ignore[attr-defined]
            if count == 1:
                self._client.expire(redis_key, int(window_seconds) * 2)  # type: ignore[attr-defined]
            ttl = int(self._client.ttl(redis_key))  # type: ignore[attr-defined]
            reset_after = float(ttl if ttl > 0 else window_seconds)
        except Exception as exc:
            raise RateLimitBackendError(type(exc).__name__) from exc
        return RateLimitDecision(
            allowed=count <= limit,
            limit=limit,
            remaining=max(0, limit - count),
            reset_after_seconds=reset_after,
        )

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()  # type: ignore[attr-defined]
            except Exception:
                pass


class ResilientRateLimiter:
    """Use Redis, falling back to local memory only when configured to fail open."""

    def __init__(
        self,
        *,
        primary: RateLimiter,
        fallback: RateLimiter,
        fail_closed: bool,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._fail_closed = fail_closed
        self._warned = False

    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision:
        try:
            return self._primary.check(key, limit, window_seconds)
        except RateLimitBackendError as exc:
            if not self._warned:
                logger.warning(
                    "rate limit backend unavailable",
                    extra={"error_type": type(exc).__name__},
                )
                self._warned = True
            if self._fail_closed:
                raise
            return self._fallback.check(key, limit, window_seconds)

    def close(self) -> None:
        self._primary.close()
        self._fallback.close()


def build_rate_limiter(settings: RateLimitSettings) -> RateLimiter:
    if not settings.enabled:
        return DisabledRateLimiter()
    fallback = MemoryRateLimiter(max_buckets=settings.max_buckets)
    if settings.backend == "memory":
        return fallback
    if settings.backend == "redis":
        if not settings.redis_url:
            raise ValueError("redis rate-limit backend requires redis_url")
        primary = RedisRateLimiter(
            url=settings.redis_url,
            socket_timeout_seconds=settings.redis_socket_timeout_seconds,
            prefix="pai_metering:ratelimit",
        )
        return ResilientRateLimiter(
            primary=primary,
            fallback=fallback,
            fail_closed=settings.fail_closed,
        )
    raise ValueError("unsupported rate-limit backend")


def _enforce(
    request: Request,
    response: Response,
    principal: Principal,
    kind: str,
) -> None:
    settings: AppConfig = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    limit = (
        settings.rate_limit.ingest_per_minute
        if kind == "ingest"
        else settings.rate_limit.read_per_minute
    )
    try:
        decision = limiter.check(f"{kind}:{principal.key_id}", limit, WINDOW_SECONDS)
    except RateLimitBackendError:
        raise APIError(
            503,
            "rate_limit_unavailable",
            "The rate-limit backend is unavailable and the service is configured to fail closed.",
            error_type="service_unavailable",
        ) from None

    headers = {
        "X-RateLimit-Limit": str(decision.limit),
        "X-RateLimit-Remaining": str(decision.remaining),
        "X-RateLimit-Reset": str(max(1, int(math.ceil(decision.reset_after_seconds)))),
    }
    if decision.allowed:
        response.headers.update(headers)
        return

    metrics.RATE_LIMIT_REJECTIONS.labels(kind=kind).inc()
    retry_after = str(max(1, int(math.ceil(decision.reset_after_seconds))))
    headers["Retry-After"] = retry_after
    raise APIError(
        429,
        "rate_limited",
        "Rate limit exceeded. Retry after the indicated interval.",
        error_type="rate_limit_error",
        headers=headers,
    )


def ingest_access(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(require_scope("ingest"))],
) -> Principal:
    _enforce(request, response, principal, "ingest")
    return principal


def read_access(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(require_scope("read"))],
) -> Principal:
    _enforce(request, response, principal, "read")
    return principal


def admin_access(
    request: Request,
    response: Response,
    principal: Annotated[Principal, Depends(require_scope("admin"))],
) -> Principal:
    _enforce(request, response, principal, "read")
    return principal