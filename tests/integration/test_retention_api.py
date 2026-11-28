from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from inference_usage_metering.models import AuditEvent
from inference_usage_metering.timeutils import format_datetime, utcnow


def test_admin_retention_dry_run_and_delete(
    client: TestClient,
    keys: dict[str, str],
    auth: Callable[[str], dict[str, str]],
    event_factory: Callable[..., dict[str, Any]],
    db_session: Any,
) -> None:
    old_started = utcnow().replace(microsecond=0) - timedelta(days=5)
    event = event_factory(
        started_at=format_datetime(old_started),
        completed_at=format_datetime(old_started + timedelta(seconds=2)),
    )
    assert (
        client.post(
            "/v1/events", json=event, headers=auth(keys["acme_ingest_key"])
        ).status_code
        == 201
    )

    forbidden = client.post(
        "/v1/admin/retention/run",
        json={"days": 1, "dry_run": True},
        headers=auth(keys["acme_read_key"]),
    )
    assert forbidden.status_code == 403

    dry = client.post(
        "/v1/admin/retention/run",
        json={"days": 1, "batch_size": 2, "dry_run": True},
        headers=auth(keys["admin_key"]),
    )
    assert dry.status_code == 200
    assert dry.json()["would_delete"] == 1
    assert dry.json()["deleted"] == 0
    assert dry.json()["dry_run"] is True

    deleted = client.post(
        "/v1/admin/retention/run",
        json={"days": 1, "batch_size": 2},
        headers=auth(keys["admin_key"]),
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] == 1
    assert deleted.json()["dry_run"] is False
    assert "API-key and audit records are retained" in deleted.json()["note"]

    usage = client.get("/v1/usage", headers=auth(keys["acme_read_key"]))
    assert usage.json()["totals"]["requests"] == 0

    audits = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action == "retention.ran")
    ).all()
    assert len(audits) >= 2
    assert all("metadata" not in str(audit.detail).lower() for audit in audits)