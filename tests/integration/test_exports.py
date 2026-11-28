from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient

from inference_usage_metering.config import AppConfig
from inference_usage_metering.ids import new_event_id
from inference_usage_metering.serialization import EXPORT_COLUMNS
from inference_usage_metering.timeutils import format_datetime, utcnow


def _make_event(
    factory: Callable[..., dict[str, Any]],
    *,
    tenant_id: str = "tenant_acme",
    status: str = "success",
    usage_status: str = "available",
    tokens: tuple[int | None, int | None, int | None] = (10, 20, 30),
    api_key_id: str | None = None,
    minutes_ago: int = 5,
) -> dict[str, Any]:
    started = utcnow().replace(microsecond=0) - timedelta(minutes=minutes_ago)
    return factory(
        event_id=new_event_id(),
        tenant_id=tenant_id,
        api_key_id=api_key_id,
        status=status,
        usage_status=usage_status,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        total_tokens=tokens[2],
        started_at=format_datetime(started),
        completed_at=format_datetime(started + timedelta(seconds=2)),
        duration_ms=2000,
    )


def test_csv_and_json_exports(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    events = [
        _make_event(event_factory, tokens=(10, 20, 30), minutes_ago=5),
        _make_event(event_factory, tokens=(40, 50, 90), minutes_ago=3),
        _make_event(
            event_factory,
            status="cancelled",
            usage_status="unavailable",
            tokens=(None, None, None),
            minutes_ago=1,
        ),
        _make_event(
            event_factory,
            tenant_id="tenant_globex",
            api_key_id=keys["globex_ingest_id"],
            minutes_ago=2,
        ),
    ]
    for event in events[:3]:
        assert (
            client.post(
                "/v1/events", json=event, headers=auth(keys["acme_ingest_key"])
            ).status_code
            == 201
        )
    assert (
        client.post(
            "/v1/events", json=events[3], headers=auth(keys["admin_key"])
        ).status_code
        == 201
    )

    csv_response = client.get(
        "/v1/usage/export",
        params={"format": "csv"},
        headers=auth(keys["admin_key"]),
    )
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.headers["content-disposition"].startswith("attachment; filename=")
    assert csv_response.headers["content-disposition"].endswith('.csv"')
    assert csv_response.headers["x-export-rows"] == "4"
    reader = csv.DictReader(io.StringIO(csv_response.text))
    assert tuple(reader.fieldnames or ()) == EXPORT_COLUMNS
    rows = list(reader)
    assert len(rows) == 4
    cancelled_rows = [row for row in rows if row["status"] == "cancelled"]
    assert len(cancelled_rows) == 1
    assert cancelled_rows[0]["input_tokens"] == ""
    assert "metadata" not in (reader.fieldnames or [])

    json_response = client.get(
        "/v1/usage/export",
        params={"format": "json"},
        headers=auth(keys["admin_key"]),
    )
    assert json_response.status_code == 200
    assert json_response.headers["content-type"].startswith("application/json")
    assert json_response.headers["content-disposition"].endswith('.json"')
    envelope = json.loads(json_response.text)
    assert envelope["meta"]["format"] == "json"
    assert envelope["meta"]["count"] == 4
    assert envelope["meta"]["metadata_included"] is False
    assert len(envelope["data"]) == 4
    assert all("metadata" not in row for row in envelope["data"])
    cancelled = [row for row in envelope["data"] if row["status"] == "cancelled"][0]
    assert cancelled["input_tokens"] is None
    assert cancelled["usage_status"] == "unavailable"

    acme_csv = client.get(
        "/v1/usage/export",
        params={"format": "csv"},
        headers=auth(keys["acme_read_key"]),
    )
    acme_rows = list(csv.DictReader(io.StringIO(acme_csv.text)))
    assert len(acme_rows) == 3
    assert {row["tenant_id"] for row in acme_rows} == {"tenant_acme"}

    forbidden = client.get(
        "/v1/usage/export",
        params={"format": "csv", "tenant_id": "tenant_globex"},
        headers=auth(keys["acme_read_key"]),
    )
    assert forbidden.status_code == 403

    invalid = client.get(
        "/v1/usage/export",
        params={"format": "xml"},
        headers=auth(keys["admin_key"]),
    )
    assert invalid.status_code == 422


def test_export_row_limit_is_enforced(
    make_client: Callable[[AppConfig], TestClient],
    settings: AppConfig,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    custom = settings.model_copy(deep=True)
    custom.aggregation.max_export_rows = 1
    with make_client(custom) as scoped_client:
        for minutes in (5, 4):
            event = _make_event(event_factory, minutes_ago=minutes)
            response = scoped_client.post(
                "/v1/events", json=event, headers=auth(keys["acme_ingest_key"])
            )
            assert response.status_code == 201
        export = scoped_client.get(
            "/v1/usage/export",
            params={"format": "json"},
            headers=auth(keys["admin_key"]),
        )
    assert export.status_code == 422
    assert export.json()["error"]["code"] == "export_too_large"