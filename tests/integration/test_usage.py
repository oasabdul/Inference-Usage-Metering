from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from inference_usage_metering.ids import new_event_id
from inference_usage_metering.timeutils import format_datetime, utcnow


def _event(
    factory: Callable[..., dict[str, Any]],
    *,
    days_ago: float,
    model: str = "chat",
    status: str = "success",
    usage_status: str = "available",
    tokens: tuple[int | None, int | None, int | None] = (10, 20, 30),
    tenant_id: str = "tenant_acme",
    api_key_id: str | None = None,
) -> dict[str, Any]:
    started = utcnow().replace(microsecond=0) - timedelta(days=days_ago)
    completed = started + timedelta(seconds=2)
    return factory(
        event_id=new_event_id(),
        tenant_id=tenant_id,
        api_key_id=api_key_id,
        model=model,
        status=status,
        usage_status=usage_status,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        total_tokens=tokens[2],
        started_at=format_datetime(started),
        completed_at=format_datetime(completed),
        duration_ms=2000,
    )


def _seed_usage(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    factory: Callable[..., dict[str, Any]],
) -> None:
    acme_events = [
        _event(factory, days_ago=2, model="chat", tokens=(10, 20, 30)),
        _event(factory, days_ago=1, model="summarize", tokens=(40, 50, 90)),
        _event(
            factory,
            days_ago=1,
            model="chat",
            status="failed",
            tokens=(5, 5, 10),
        ),
    ]
    for payload in acme_events:
        response = client.post(
            "/v1/events", json=payload, headers=auth(keys["acme_ingest_key"])
        )
        assert response.status_code == 201, response.text

    globex = _event(
        factory,
        days_ago=1,
        model="chat",
        tokens=(7, 8, 15),
        tenant_id="tenant_globex",
        api_key_id=keys["globex_ingest_id"],
    )
    response = client.post("/v1/events", json=globex, headers=auth(keys["admin_key"]))
    assert response.status_code == 201, response.text


def _window() -> dict[str, str]:
    now = utcnow()
    return {
        "start": format_datetime(now - timedelta(days=10)),
        "end": format_datetime(now + timedelta(minutes=1)),
    }


def test_totals_and_tenant_isolation(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()

    admin = client.get("/v1/usage", params=params, headers=auth(keys["admin_key"]))
    assert admin.status_code == 200
    totals = admin.json()["totals"]
    assert totals["requests"] == 4
    assert totals["successful"] == 3
    assert totals["failed"] == 1
    assert totals["cancelled"] == 0
    assert totals["partial"] == 0
    assert totals["input_tokens"] == 57
    assert totals["output_tokens"] == 78
    assert totals["total_tokens"] == 135
    assert totals["usage_coverage"] == 1.0
    assert admin.json()["meta"]["tenant_id"] is None

    acme = client.get(
        "/v1/usage", params=params, headers=auth(keys["acme_read_key"])
    )
    assert acme.status_code == 200
    assert acme.json()["totals"]["requests"] == 3
    assert acme.json()["totals"]["input_tokens"] == 50
    assert acme.json()["totals"]["total_tokens"] == 120
    assert acme.json()["meta"]["tenant_id"] == "tenant_acme"

    globex = client.get(
        "/v1/usage",
        params={**params, "tenant_id": "tenant_globex"},
        headers=auth(keys["admin_key"]),
    )
    assert globex.json()["totals"]["requests"] == 1

    by_key = client.get(
        "/v1/usage",
        params={**params, "api_key_id": keys["acme_ingest_id"]},
        headers=auth(keys["acme_read_key"]),
    )
    assert by_key.status_code == 200
    assert by_key.json()["totals"]["requests"] == 3
    assert by_key.json()["totals"]["input_tokens"] == 50

    key_groups = client.get(
        "/v1/usage",
        params={**params, "group_by": "api_key_id"},
        headers=auth(keys["admin_key"]),
    )
    assert key_groups.status_code == 200
    assert {row["api_key_id"] for row in key_groups.json()["series"]} == {
        keys["acme_ingest_id"],
        keys["globex_ingest_id"],
    }

    forbidden = client.get(
        "/v1/usage",
        params={**params, "tenant_id": "tenant_globex"},
        headers=auth(keys["acme_read_key"]),
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "tenant_mismatch"


def test_daily_monthly_models_and_customers(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()

    daily = client.get(
        "/v1/usage/daily", params=params, headers=auth(keys["admin_key"])
    )
    assert daily.status_code == 200
    daily_rows = daily.json()["data"]
    assert len(daily_rows) >= 2
    assert sum(row["requests"] for row in daily_rows) == 4
    assert all("date" in row for row in daily_rows)

    daily_status = client.get(
        "/v1/usage/daily",
        params={**params, "group_by": "status"},
        headers=auth(keys["admin_key"]),
    )
    assert daily_status.status_code == 200
    assert all("status" in row for row in daily_status.json()["data"])

    monthly = client.get(
        "/v1/usage/monthly", params=params, headers=auth(keys["admin_key"])
    )
    assert monthly.status_code == 200
    assert monthly.json()["data"]
    assert "month" in monthly.json()["data"][0]

    series = client.get(
        "/v1/usage",
        params={**params, "granularity": "day", "group_by": "model,status"},
        headers=auth(keys["admin_key"]),
    )
    assert series.status_code == 200
    assert series.json()["series"]
    assert {"date", "model", "status"} <= set(series.json()["series"][0])

    models = client.get(
        "/v1/usage/models", params=params, headers=auth(keys["admin_key"])
    )
    assert models.status_code == 200
    model_rows = {row["model"]: row for row in models.json()["data"]}
    assert model_rows["chat"]["requests"] == 3
    assert model_rows["summarize"]["requests"] == 1
    assert models.json()["meta"]["grouped_by"] == ["model"]

    customers = client.get(
        "/v1/usage/customers", params=params, headers=auth(keys["admin_key"])
    )
    assert customers.status_code == 200
    customer_rows = {row["tenant_id"]: row for row in customers.json()["data"]}
    assert customer_rows["tenant_acme"]["requests"] == 3
    assert customer_rows["tenant_globex"]["requests"] == 1

    acme_customers = client.get(
        "/v1/usage/customers", params=params, headers=auth(keys["acme_read_key"])
    )
    assert acme_customers.status_code == 200
    assert [row["tenant_id"] for row in acme_customers.json()["data"]] == ["tenant_acme"]
    assert acme_customers.json()["data"][0]["requests"] == 3


def test_status_filter_and_null_token_sums(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    response = client.get(
        "/v1/usage",
        params={**_window(), "status": "failed"},
        headers=auth(keys["admin_key"]),
    )
    assert response.status_code == 200
    totals = response.json()["totals"]
    assert totals["requests"] == 1
    assert totals["failed"] == 1
    assert totals["successful"] == 0
    assert totals["input_tokens"] is None
    assert totals["output_tokens"] is None
    assert totals["total_tokens"] is None
    assert totals["usage_coverage"] == 1.0


def test_pagination_and_page_limit(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()
    first = client.get(
        "/v1/usage/models",
        params={**params, "limit": 1},
        headers=auth(keys["admin_key"]),
    )
    assert first.status_code == 200
    assert len(first.json()["data"]) == 1
    assert first.json()["meta"]["has_more"] is True

    second = client.get(
        "/v1/usage/models",
        params={**params, "limit": 1, "offset": 1},
        headers=auth(keys["admin_key"]),
    )
    assert second.status_code == 200
    assert len(second.json()["data"]) == 1
    assert second.json()["meta"]["has_more"] is False

    too_large = client.get(
        "/v1/usage/models",
        params={**params, "limit": 51},
        headers=auth(keys["admin_key"]),
    )
    assert too_large.status_code == 422
    assert too_large.json()["error"]["code"] == "limit_too_large"

    invalid_group = client.get(
        "/v1/usage/daily",
        params={**params, "group_by": "month"},
        headers=auth(keys["admin_key"]),
    )
    assert invalid_group.status_code == 422
    assert invalid_group.json()["error"]["code"] == "invalid_group_by"


def test_key_usage_aggregation(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    response = client.get(
        "/v1/usage/keys", params=_window(), headers=auth(keys["admin_key"])
    )
    assert response.status_code == 200
    payload = response.json()
    rows = {row["api_key_id"]: row for row in payload["data"]}
    assert set(rows) == {keys["acme_ingest_id"], keys["globex_ingest_id"]}

    acme = rows[keys["acme_ingest_id"]]
    assert acme["requests"] == 3
    assert acme["successful"] == 2
    assert acme["failed"] == 1
    assert acme["cancelled"] == 0
    assert acme["partial"] == 0
    assert acme["input_tokens"] == 50
    assert acme["output_tokens"] == 70
    assert acme["total_tokens"] == 120
    assert acme["usage_coverage"] == 1.0

    globex = rows[keys["globex_ingest_id"]]
    assert globex["requests"] == 1
    assert globex["successful"] == 1
    assert globex["input_tokens"] == 7
    assert globex["total_tokens"] == 15
    assert payload["meta"]["grouped_by"] == ["api_key_id"]
    assert payload["meta"]["has_more"] is False
    assert payload["meta"]["limit"] == 10
    assert payload["meta"]["offset"] == 0


def test_key_usage_tenant_isolation_and_scope(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()

    acme = client.get(
        "/v1/usage/keys", params=params, headers=auth(keys["acme_read_key"])
    )
    assert acme.status_code == 200
    assert [row["api_key_id"] for row in acme.json()["data"]] == [keys["acme_ingest_id"]]
    assert acme.json()["data"][0]["requests"] == 3
    assert acme.json()["meta"]["tenant_id"] == "tenant_acme"

    globex = client.get(
        "/v1/usage/keys", params=params, headers=auth(keys["globex_read_key"])
    )
    assert globex.status_code == 200
    assert [row["api_key_id"] for row in globex.json()["data"]] == [
        keys["globex_ingest_id"]
    ]

    forbidden = client.get(
        "/v1/usage/keys",
        params={**params, "tenant_id": "tenant_globex"},
        headers=auth(keys["acme_read_key"]),
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "tenant_mismatch"

    admin_globex = client.get(
        "/v1/usage/keys",
        params={**params, "tenant_id": "tenant_globex"},
        headers=auth(keys["admin_key"]),
    )
    assert admin_globex.status_code == 200
    assert [row["api_key_id"] for row in admin_globex.json()["data"]] == [
        keys["globex_ingest_id"]
    ]

    ingest_scope = client.get(
        "/v1/usage/keys", params=params, headers=auth(keys["acme_ingest_key"])
    )
    assert ingest_scope.status_code == 403
    assert ingest_scope.json()["error"]["code"] == "insufficient_scope"


def test_key_usage_filters_and_empty_results(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()

    by_key = client.get(
        "/v1/usage/keys",
        params={**params, "api_key_id": keys["acme_ingest_id"]},
        headers=auth(keys["admin_key"]),
    )
    assert by_key.status_code == 200
    assert [row["api_key_id"] for row in by_key.json()["data"]] == [keys["acme_ingest_id"]]
    assert by_key.json()["data"][0]["requests"] == 3

    by_model = client.get(
        "/v1/usage/keys",
        params={**params, "model": "chat"},
        headers=auth(keys["admin_key"]),
    )
    assert by_model.status_code == 200
    model_rows = {row["api_key_id"]: row["requests"] for row in by_model.json()["data"]}
    assert model_rows == {keys["acme_ingest_id"]: 2, keys["globex_ingest_id"]: 1}

    failed = client.get(
        "/v1/usage/keys",
        params={**params, "status": "failed"},
        headers=auth(keys["admin_key"]),
    )
    assert failed.status_code == 200
    failed_row = failed.json()["data"][0]
    assert failed_row["api_key_id"] == keys["acme_ingest_id"]
    assert failed_row["requests"] == 1
    assert failed_row["failed"] == 1
    assert failed_row["input_tokens"] is None
    assert failed_row["total_tokens"] is None
    assert failed_row["usage_coverage"] == 1.0

    empty_window = client.get(
        "/v1/usage/keys",
        params={
            "start": "2020-01-01T00:00:00Z",
            "end": "2020-01-02T00:00:00Z",
        },
        headers=auth(keys["admin_key"]),
    )
    assert empty_window.status_code == 200
    assert empty_window.json()["data"] == []
    assert empty_window.json()["meta"]["has_more"] is False


def test_key_usage_pagination_and_invalid_window(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    _seed_usage(client, keys, auth, event_factory)
    params = _window()

    first = client.get(
        "/v1/usage/keys",
        params={**params, "limit": 1},
        headers=auth(keys["admin_key"]),
    )
    assert first.status_code == 200
    assert len(first.json()["data"]) == 1
    assert first.json()["meta"]["has_more"] is True

    second = client.get(
        "/v1/usage/keys",
        params={**params, "limit": 1, "offset": 1},
        headers=auth(keys["admin_key"]),
    )
    assert second.status_code == 200
    assert len(second.json()["data"]) == 1
    assert second.json()["meta"]["has_more"] is False

    all_rows = client.get(
        "/v1/usage/keys", params=params, headers=auth(keys["admin_key"])
    ).json()["data"]
    ordered = [first.json()["data"][0], second.json()["data"][0]]
    assert [row["api_key_id"] for row in ordered] == sorted(
        row["api_key_id"] for row in all_rows
    )

    too_large = client.get(
        "/v1/usage/keys",
        params={**params, "limit": 51},
        headers=auth(keys["admin_key"]),
    )
    assert too_large.status_code == 422
    assert too_large.json()["error"]["code"] == "limit_too_large"

    invalid_window = client.get(
        "/v1/usage/keys",
        params={"start": "2026-11-26T10:00:00Z", "end": "2026-11-26T10:00:00Z"},
        headers=auth(keys["acme_read_key"]),
    )
    assert invalid_window.status_code == 422
    assert invalid_window.json()["error"]["code"] == "invalid_time_range"


def test_half_open_time_window(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    started = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    payload = event_factory(
        event_id=new_event_id(),
        started_at=format_datetime(started),
        completed_at=format_datetime(started + timedelta(seconds=2)),
    )
    response = client.post(
        "/v1/events", json=payload, headers=auth(keys["acme_ingest_key"])
    )
    assert response.status_code == 201

    included = client.get(
        "/v1/usage",
        params={
            "start": "2026-11-26T10:00:00Z",
            "end": "2026-11-26T10:00:01Z",
        },
        headers=auth(keys["acme_read_key"]),
    )
    assert included.json()["totals"]["requests"] == 1

    excluded = client.get(
        "/v1/usage",
        params={
            "start": "2026-11-26T10:00:01Z",
            "end": "2026-11-26T10:00:02Z",
        },
        headers=auth(keys["acme_read_key"]),
    )
    assert excluded.status_code == 200
    assert excluded.json()["totals"]["requests"] == 0

    invalid_range = client.get(
        "/v1/usage",
        params={
            "start": "2026-11-26T10:00:00Z",
            "end": "2026-11-26T10:00:00Z",
        },
        headers=auth(keys["acme_read_key"]),
    )
    assert invalid_range.status_code == 422
    assert invalid_range.json()["error"]["code"] == "invalid_time_range"