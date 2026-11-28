from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from inference_usage_metering.config import AppConfig
from inference_usage_metering.ids import new_event_id
from inference_usage_metering.models import ApiKey, AuditEvent, UsageEvent
from inference_usage_metering.retention import run_retention
from inference_usage_metering.security import create_api_key
from inference_usage_metering.timeutils import utcnow


def _store(session: Session, started_at: datetime) -> None:
    session.add(
        UsageEvent(
            event_id=new_event_id(),
            request_id=None,
            tenant_id="tenant_acme",
            api_key_id="key_" + "a" * 32,
            model="chat",
            input_tokens=1,
            output_tokens=2,
            total_tokens=3,
            started_at=started_at,
            completed_at=started_at + timedelta(seconds=1),
            duration_ms=1000,
            status="success",
            runtime="vllm",
            gpu_node=None,
            usage_status="available",
            event_metadata={},
            received_at=utcnow(),
        )
    )


def test_retention_deletes_old_events_in_batches_and_keeps_key_audit(
    settings: AppConfig, db_session: Any
) -> None:
    create_api_key(
        db_session,
        tenant_id="tenant_acme",
        scope="ingest",
        settings=settings.auth,
    )
    now = utcnow()
    for index in range(5):
        _store(db_session, now - timedelta(days=10, seconds=index))
    _store(db_session, now - timedelta(hours=1))
    db_session.commit()

    audit_before = db_session.scalar(select(func.count()).select_from(AuditEvent))
    keys_before = db_session.scalar(select(func.count()).select_from(ApiKey))

    result = run_retention(
        db_session,
        cutoff=now - timedelta(days=1),
        batch_size=2,
        days=1,
    )
    assert result.deleted == 5
    assert result.batches >= 3
    remaining = db_session.scalars(select(UsageEvent)).all()
    assert len(remaining) == 1
    assert remaining[0].started_at > now - timedelta(days=1)
    assert db_session.scalar(select(func.count()).select_from(AuditEvent)) == audit_before
    assert db_session.scalar(select(func.count()).select_from(ApiKey)) == keys_before


def test_retention_dry_run_counts_without_deleting(db_session: Any) -> None:
    now = utcnow()
    for index in range(3):
        _store(db_session, now - timedelta(days=5, seconds=index))
    db_session.commit()
    result = run_retention(
        db_session,
        cutoff=now - timedelta(days=1),
        batch_size=2,
        dry_run=True,
        days=1,
    )
    assert result.dry_run
    assert result.would_delete == 3
    assert result.deleted == 0
    assert db_session.scalar(select(func.count()).select_from(UsageEvent)) == 3