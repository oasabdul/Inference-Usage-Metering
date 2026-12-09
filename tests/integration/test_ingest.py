from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient

from inference_usage_metering.config import AppConfig


def test_single_event_is_idempotent(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    payload = event_factory()
    first = client.post(
        "/v1/events", json=payload, headers=auth(keys["acme_ingest_key"])
    )
    assert first.status_code == 201
    assert first.json()["duplicate"] is False
    assert first.json()["event_id"] == payload["event_id"]

    changed = dict(payload, input_tokens=999, output_tokens=999, total_tokens=1998)
    duplicate = client.post(
        "/v1/events", json=changed, headers=auth(keys["acme_ingest_key"])
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True

    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert usage.status_code == 200
    assert usage.json()["totals"]["requests"] == 1
    assert usage.json()["totals"]["input_tokens"] == 10
    assert usage.json()["totals"]["output_tokens"] == 20


def test_batch_mixed_results_do_not_abort(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    valid = event_factory()
    duplicate = dict(valid)
    invalid = event_factory(
        usage_status="unavailable",
    )
    forbidden = event_factory(metadata={"prompt": "TOP-SECRET-VALUE"})
    response = client.post(
        "/v1/events/batch",
        json={"events": [valid, duplicate, invalid, forbidden]},
        headers=auth(keys["acme_ingest_key"]),
    )
    assert response.status_code == 207, response.text
    payload = response.json()
    assert [item["status"] for item in payload["results"]] == [
        "created",
        "duplicate",
        "error",
        "error",
    ]
    assert payload["summary"] == {
        "received": 4,
        "created": 1,
        "duplicate": 1,
        "errors": 2,
    }
    assert payload["results"][2]["error"]["code"] == "invalid_event"
    assert payload["results"][3]["error"]["code"] == "forbidden_field"
    assert "TOP-SECRET-VALUE" not in response.text

    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert usage.json()["totals"]["requests"] == 1


def test_atomic_batch_rejects_all_on_error(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    valid = event_factory()
    invalid = event_factory(usage_status="available", input_tokens=None)
    response = client.post(
        "/v1/events/batch",
        json={"events": [valid, invalid], "atomic": True},
        headers=auth(keys["acme_ingest_key"]),
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "atomic_batch_failed"
    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert usage.json()["totals"]["requests"] == 0


def test_batch_size_limit(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    events = [event_factory() for _ in range(6)]
    response = client.post(
        "/v1/events/batch",
        json={"events": events},
        headers=auth(keys["acme_ingest_key"]),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "batch_too_large"

    empty = client.post(
        "/v1/events/batch",
        json={"events": []},
        headers=auth(keys["acme_ingest_key"]),
    )
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "empty_batch"


def test_tenant_mismatch_rejected(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    response = client.post(
        "/v1/events",
        json=event_factory(tenant_id="tenant_globex"),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "tenant_mismatch"
    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert usage.json()["totals"]["requests"] == 0


def test_event_api_key_must_belong_to_tenant(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    response = client.post(
        "/v1/events",
        json=event_factory(api_key_id=keys["globex_ingest_id"]),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "api_key_tenant_mismatch"

    unknown = client.post(
        "/v1/events",
        json=event_factory(api_key_id="key_" + "f" * 32),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "api_key_not_found"


def test_admin_can_ingest_cross_tenant_without_attribution_key(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    event = event_factory(tenant_id="tenant_globex")
    response = client.post("/v1/events", json=event, headers=auth(keys["admin_key"]))
    assert response.status_code == 201, response.text
    detail = client.get(
        f"/v1/events/{event['event_id']}", headers=auth(keys["admin_key"])
    )
    assert detail.status_code == 200
    assert detail.json()["api_key_id"] == keys["admin_id"]


def test_failed_cancelled_partial_and_missing_usage(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    success = event_factory()
    failed = event_factory(
        status="failed",
        input_tokens=5,
        output_tokens=5,
        total_tokens=10,
    )
    cancelled = event_factory(
        status="cancelled",
        usage_status="unavailable",
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
    )
    partial = event_factory(
        status="partial",
        usage_status="partial",
        input_tokens=50,
        output_tokens=None,
        total_tokens=None,
    )
    for payload in (success, failed, cancelled, partial):
        response = client.post(
            "/v1/events", json=payload, headers=auth(keys["acme_ingest_key"])
        )
        assert response.status_code == 201, response.text

    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"])).json()["totals"]
    assert usage["requests"] == 4
    assert usage["successful"] == 1
    assert usage["failed"] == 1
    assert usage["cancelled"] == 1
    assert usage["partial"] == 1
    assert usage["input_tokens"] == 10
    assert usage["output_tokens"] == 20
    assert usage["total_tokens"] == 30
    assert usage["usage_coverage"] == 0.5
    assert usage["available_usage_events"] == 2
    assert usage["partial_usage_events"] == 1
    assert usage["unavailable_usage_events"] == 1

    cancelled_detail = client.get(
        f"/v1/events/{cancelled['event_id']}", headers=auth(keys["acme_read_key"])
    )
    assert cancelled_detail.status_code == 200
    assert cancelled_detail.json()["input_tokens"] is None
    assert cancelled_detail.json()["usage_status"] == "unavailable"
    assert cancelled_detail.json()["metadata"] == {"route": "test"}


def test_content_denylist_and_unknown_fields(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    prompt = client.post(
        "/v1/events",
        json=event_factory(prompt="TOP-SECRET-PROMPT"),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert prompt.status_code == 422
    assert prompt.json()["error"]["code"] == "forbidden_field"
    assert "TOP-SECRET-PROMPT" not in prompt.text

    nested = client.post(
        "/v1/events",
        json=event_factory(metadata={"completion": "TOP-SECRET-COMPLETION"}),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert nested.status_code == 422
    assert nested.json()["error"]["code"] == "forbidden_field"
    assert "TOP-SECRET-COMPLETION" not in nested.text

    unknown = client.post(
        "/v1/events",
        json=event_factory(not_a_field=True),
        headers=auth(keys["acme_ingest_key"]),
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "unknown_field"


def test_configurable_denylist(
    make_client: Callable[[AppConfig], TestClient],
    settings: AppConfig,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    custom = settings.model_copy(deep=True)
    custom.ingestion.denied_metadata_keys = ["internal_note"]
    with make_client(custom) as scoped_client:
        response = scoped_client.post(
            "/v1/events",
            json=event_factory(metadata={"internal_note": "private"}),
            headers=auth(keys["acme_ingest_key"]),
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "forbidden_field"


def test_invalid_json_returns_400(
    client: TestClient, keys: dict[str, str], auth: Callable[[str], dict[str, str]]
) -> None:
    headers = {**auth(keys["acme_ingest_key"]), "Content-Type": "application/json"}
    response = client.post("/v1/events", content=b"{not-valid-json", headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_json"


def test_oversized_body_returns_413(
    client: TestClient, keys: dict[str, str], auth: Callable[[str], dict[str, str]]
) -> None:
    body = b'{"event_id":"evt_' + b"a" * 5000 + b'"}'
    response = client.post(
        "/v1/events",
        content=body,
        headers={**auth(keys["acme_ingest_key"]), "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_duration_mismatch_warns(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    payload = event_factory()
    started = datetime.fromisoformat(payload["started_at"].replace("Z", "+00:00"))
    payload["completed_at"] = (started + timedelta(seconds=10)).isoformat().replace(
        "+00:00", "Z"
    )
    payload["duration_ms"] = 1000
    response = client.post(
        "/v1/events", json=payload, headers=auth(keys["acme_ingest_key"])
    )
    assert response.status_code == 201
    assert response.json()["warnings"][0]["code"] == "duration_mismatch"


def test_event_retrieval_tenant_isolation_and_scope(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    event = event_factory()
    client.post("/v1/events", json=event, headers=auth(keys["acme_ingest_key"]))
    path = f"/v1/events/{event['event_id']}"

    acme_detail = client.get(path, headers=auth(keys["acme_read_key"]))
    assert acme_detail.status_code == 200
    assert acme_detail.json()["received_at"].endswith("Z")
    assert client.get(path, headers=auth(keys["admin_key"])).status_code == 200
    assert client.get(path, headers=auth(keys["globex_read_key"])).status_code == 404
    assert client.get(path, headers=auth(keys["acme_ingest_key"])).status_code == 403
    assert (
        client.get("/v1/events/evt_wrong", headers=auth(keys["acme_read_key"])).status_code
        == 422
    )


def test_cross_tenant_duplicate_id_is_conflict(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    acme_event = event_factory()
    first = client.post(
        "/v1/events", json=acme_event, headers=auth(keys["acme_ingest_key"])
    )
    assert first.status_code == 201

    globex_event = event_factory(
        event_id=acme_event["event_id"], tenant_id="tenant_globex"
    )
    conflict = client.post(
        "/v1/events", json=globex_event, headers=auth(keys["globex_ingest_key"])
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "event_id_conflict"

    acme_usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert acme_usage.json()["totals"]["requests"] == 1
    globex_usage = client.get("/v1/usage", headers=auth(keys["globex_read_key"]))
    assert globex_usage.json()["totals"]["requests"] == 0

def test_batch_cross_tenant_duplicate_is_per_item_error(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    acme_event = event_factory()
    first = client.post(
        "/v1/events", json=acme_event, headers=auth(keys["acme_ingest_key"])
    )
    assert first.status_code == 201

    conflicting = event_factory(
        event_id=acme_event["event_id"], tenant_id="tenant_globex"
    )
    fresh = event_factory(tenant_id="tenant_globex")
    response = client.post(
        "/v1/events/batch",
        json={"events": [conflicting, fresh]},
        headers=auth(keys["globex_ingest_key"]),
    )
    assert response.status_code == 207, response.text
    payload = response.json()
    assert payload["summary"] == {
        "received": 2,
        "created": 1,
        "duplicate": 0,
        "errors": 1,
    }
    assert [item["status"] for item in payload["results"]] == ["error", "created"]
    assert payload["results"][0]["error"]["code"] == "event_id_conflict"
    assert payload["results"][1]["event_id"] == fresh["event_id"]

    globex_usage = client.get("/v1/usage", headers=auth(keys["globex_read_key"]))
    assert globex_usage.json()["totals"]["requests"] == 1


def test_atomic_batch_cross_tenant_conflict_rolls_back_valid_siblings(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    acme_event = event_factory()
    first = client.post(
        "/v1/events", json=acme_event, headers=auth(keys["acme_ingest_key"])
    )
    assert first.status_code == 201

    fresh = event_factory(tenant_id="tenant_globex")
    conflicting = event_factory(
        event_id=acme_event["event_id"], tenant_id="tenant_globex"
    )
    response = client.post(
        "/v1/events/batch",
        json={"events": [fresh, conflicting], "atomic": True},
        headers=auth(keys["globex_ingest_key"]),
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "atomic_batch_failed"
    assert error["details"][0]["error"]["code"] == "event_id_conflict"

    globex_usage = client.get("/v1/usage", headers=auth(keys["globex_read_key"]))
    assert globex_usage.json()["totals"]["requests"] == 0
