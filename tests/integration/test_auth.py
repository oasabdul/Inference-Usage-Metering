from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from inference_usage_metering.config import AppConfig
from inference_usage_metering.models import ApiKey, AuditEvent
from inference_usage_metering.security import hash_api_key
from inference_usage_metering.timeutils import utcnow


def test_missing_and_malformed_credentials(
    client: TestClient,
) -> None:
    missing = client.get("/v1/usage")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "missing_api_key"
    assert missing.headers["www-authenticate"].startswith("Bearer")

    malformed = client.get("/v1/usage", headers={"Authorization": "Basic abc"})
    assert malformed.status_code == 401
    assert malformed.json()["error"]["code"] == "malformed_api_key"

    malformed_key = client.get(
        "/v1/usage", headers={"Authorization": "Bearer not-a-key"}
    )
    assert malformed_key.status_code == 401
    assert malformed_key.json()["error"]["code"] == "malformed_api_key"

    wrong_scheme = client.get("/v1/usage", headers={"X-API-Key": "nope"})
    assert wrong_scheme.status_code == 401
    assert wrong_scheme.json()["error"]["code"] == "malformed_api_key"


def test_unknown_key_and_invalid_secret(
    client: TestClient, settings: AppConfig
) -> None:
    unknown = "key_" + "0" * 32 + "." + "a" * 32
    response = client.get("/v1/usage", headers={"Authorization": f"Bearer {unknown}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"

    key_id = "key_" + "1" * 32
    # A syntactically valid but non-existent key must not reveal whether the ID exists.
    response = client.get("/v1/usage", headers={"Authorization": f"Bearer {key_id}.{'b' * 32}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_expired_and_revoked_keys_are_rejected(
    client: TestClient,
    settings: AppConfig,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    db_session: Any,
) -> None:
    expired_id = "key_" + "2" * 32
    revoked_id = "key_" + "3" * 32
    expired_plain = f"{expired_id}.{'c' * 32}"
    revoked_plain = f"{revoked_id}.{'d' * 32}"
    db_session.add(
        ApiKey(
            key_id=expired_id,
            tenant_id="tenant_acme",
            scope="read",
            key_hash=hash_api_key(expired_plain, settings.auth),
            label="expired",
            created_at=utcnow() - timedelta(days=2),
            expires_at=utcnow() - timedelta(seconds=1),
            revoked_at=None,
            last_used_at=None,
        )
    )
    db_session.add(
        ApiKey(
            key_id=revoked_id,
            tenant_id="tenant_acme",
            scope="read",
            key_hash=hash_api_key(revoked_plain, settings.auth),
            label="revoked",
            created_at=utcnow() - timedelta(days=2),
            expires_at=None,
            revoked_at=utcnow() - timedelta(seconds=1),
            last_used_at=None,
        )
    )
    db_session.commit()

    expired = client.get("/v1/usage", headers=auth(expired_plain))
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "api_key_expired"

    revoked = client.get("/v1/usage", headers=auth(revoked_plain))
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "api_key_revoked"

    assert client.get("/v1/usage", headers=auth(keys["acme_read_key"])).status_code == 200


def test_scope_enforcement(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
) -> None:
    read_cannot_ingest = client.post(
        "/v1/events", json=event_factory(), headers=auth(keys["acme_read_key"])
    )
    assert read_cannot_ingest.status_code == 403
    assert read_cannot_ingest.json()["error"]["code"] == "insufficient_scope"

    ingest_cannot_read = client.get(
        "/v1/usage", headers=auth(keys["acme_ingest_key"])
    )
    assert ingest_cannot_read.status_code == 403
    assert ingest_cannot_read.json()["error"]["code"] == "insufficient_scope"

    admin_can_read = client.get("/v1/usage", headers=auth(keys["admin_key"]))
    assert admin_can_read.status_code == 200


def test_authentication_failures_are_logged_without_plaintext(
    client: TestClient,
    caplog: Any,
    auth: Callable[[str], dict[str, str]],
) -> None:
    key_id = "key_" + "4" * 32
    plaintext = f"{key_id}.{'e' * 32}"
    with caplog.at_level(logging.WARNING, logger="inference_usage_metering.auth"):
        response = client.get("/v1/usage", headers=auth(plaintext))
    assert response.status_code == 401
    text = caplog.text
    assert "authentication failed" in text
    assert plaintext not in text
    records = [record for record in caplog.records if record.name == "inference_usage_metering.auth"]
    assert any(getattr(record, "key_id", None) == key_id for record in records)
    assert any(getattr(record, "reason", None) == "unknown_key" for record in records)


def test_admin_key_management_lifecycle(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
) -> None:
    created = client.post(
        "/v1/keys",
        json={
            "tenant_id": "tenant_acme",
            "scope": "read",
            "label": "api-created",
            "expires_at": (utcnow() + timedelta(days=1)).isoformat().replace("+00:00", "Z"),
        },
        headers=auth(keys["admin_key"]),
    )
    assert created.status_code == 201
    payload = created.json()
    assert payload["api_key"].startswith("key_")
    assert "shown only once" in payload["warning"]
    assert "key_hash" not in payload["key"]
    new_plaintext = payload["api_key"]
    new_key_id = payload["key"]["key_id"]

    listed = client.get("/v1/keys", headers=auth(keys["admin_key"]))
    assert listed.status_code == 200
    listed_payload = listed.json()
    assert any(item["key_id"] == new_key_id for item in listed_payload["data"])
    assert "key_hash" not in str(listed_payload)
    assert new_plaintext not in str(listed_payload)

    usable = client.get("/v1/usage", headers=auth(new_plaintext))
    assert usable.status_code == 200

    revoked = client.delete(f"/v1/keys/{new_key_id}", headers=auth(keys["admin_key"]))
    assert revoked.status_code == 200
    assert revoked.json()["revoked_now"] is True
    after = client.get("/v1/usage", headers=auth(new_plaintext))
    assert after.status_code == 401
    assert after.json()["error"]["code"] == "api_key_revoked"

    non_admin = client.get("/v1/keys", headers=auth(keys["acme_read_key"]))
    assert non_admin.status_code == 403
    not_found = client.delete(
        "/v1/keys/" + "key_" + "f" * 32, headers=auth(keys["admin_key"])
    )
    assert not_found.status_code == 404


def test_audit_records_never_store_plaintext(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    db_session: Any,
) -> None:
    created = client.post(
        "/v1/keys",
        json={"tenant_id": "tenant_globex", "scope": "ingest"},
        headers=auth(keys["admin_key"]),
    )
    assert created.status_code == 201
    plaintext = created.json()["api_key"]
    audits = db_session.scalars(select(AuditEvent)).all()
    assert audits
    assert plaintext not in str(audits)
    assert all(plaintext not in str(audit.detail) for audit in audits)