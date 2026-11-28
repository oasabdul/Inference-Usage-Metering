from __future__ import annotations

import pytest

from inference_usage_metering.ratelimit import (
    DisabledRateLimiter,
    MemoryRateLimiter,
    RateLimitBackendError,
    RateLimitDecision,
    ResilientRateLimiter,
)


class _FailingLimiter:
    def check(self, key: str, limit: int, window_seconds: float) -> RateLimitDecision:
        raise RateLimitBackendError("unavailable")

    def close(self) -> None:
        return None


def test_memory_limiter_sliding_window() -> None:
    now = [1000.0]
    limiter = MemoryRateLimiter(clock=lambda: now[0])
    first = limiter.check("key-a", 2, 60)
    second = limiter.check("key-a", 2, 60)
    third = limiter.check("key-a", 2, 60)

    assert first.allowed and first.remaining == 1
    assert second.allowed and second.remaining == 0
    assert not third.allowed
    assert third.reset_after_seconds > 0

    now[0] += 60.01
    assert limiter.check("key-a", 2, 60).allowed


def test_memory_limiter_separates_keys() -> None:
    limiter = MemoryRateLimiter(clock=lambda: 10.0)
    assert limiter.check("key-a", 1, 60).allowed
    assert limiter.check("key-b", 1, 60).allowed
    assert not limiter.check("key-a", 1, 60).allowed


def test_memory_limiter_bounds_bucket_count() -> None:
    limiter = MemoryRateLimiter(max_buckets=2, clock=lambda: 10.0)
    for index in range(5):
        limiter.check(f"key-{index}", 10, 60)
    assert len(limiter._buckets) == 2


def test_resilient_limiter_fails_open_to_memory() -> None:
    limiter = ResilientRateLimiter(
        primary=_FailingLimiter(),
        fallback=MemoryRateLimiter(clock=lambda: 5.0),
        fail_closed=False,
    )
    decision = limiter.check("key-a", 10, 60)
    assert decision.allowed


def test_resilient_limiter_can_fail_closed() -> None:
    limiter = ResilientRateLimiter(
        primary=_FailingLimiter(),
        fallback=MemoryRateLimiter(clock=lambda: 5.0),
        fail_closed=True,
    )
    with pytest.raises(RateLimitBackendError):
        limiter.check("key-a", 10, 60)


def test_disabled_limiter_allows_all() -> None:
    limiter = DisabledRateLimiter()
    decision = limiter.check("key-a", 1, 60)
    assert decision.allowed
    assert decision.remaining == 1