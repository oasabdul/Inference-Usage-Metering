from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from inference_usage_metering.config import AppConfig


def test_rate_limit_returns_429(
    make_client: Callable[[AppConfig], TestClient],
    settings: AppConfig,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    custom = settings.model_copy(deep=True)
    custom.rate_limit.enabled = True
    custom.rate_limit.ingest_per_minute = 2
    custom.rate_limit.read_per_minute = 1
    with make_client(custom) as client:
        for _ in range(2):
            response = client.post(
                "/v1/events",
                json=event_factory(),
                headers=auth(keys["acme_ingest_key"]),
            )
            assert response.status_code == 201
        blocked = client.post(
            "/v1/events",
            json=event_factory(),
            headers=auth(keys["acme_ingest_key"]),
        )
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "rate_limited"
        assert "Retry-After" in blocked.headers
        assert blocked.headers["x-ratelimit-remaining"] == "0"

        first_read = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
        second_read = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
        assert first_read.status_code == 200
        assert first_read.headers["x-ratelimit-limit"] == "1"
        assert second_read.status_code == 429


def test_redis_unavailable_fails_closed_when_configured(
    make_client: Callable[[AppConfig], TestClient],
    settings: AppConfig,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
) -> None:
    custom = settings.model_copy(deep=True)
    custom.rate_limit.enabled = True
    custom.rate_limit.backend = "redis"
    custom.rate_limit.redis_url = "redis://127.0.0.1:1/0"
    custom.rate_limit.redis_socket_timeout_seconds = 0.1
    custom.rate_limit.fail_closed = True
    with make_client(custom) as client:
        response = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rate_limit_unavailable"