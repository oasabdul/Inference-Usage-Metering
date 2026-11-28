from __future__ import annotations

import os
import secrets
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from inference_usage_metering.app import create_app
from inference_usage_metering.config import (
    AggregationSettings,
    AppConfig,
    AuthSettings,
    DatabaseSettings,
    RateLimitSettings,
)
from inference_usage_metering.db import (
    create_db_engine,
    create_session_factory,
    run_migrations,
    verify_schema,
)
from inference_usage_metering.models import ApiKey, AuditEvent, UsageEvent
from inference_usage_metering.security import create_api_key
from inference_usage_metering.timeutils import format_datetime, utcnow

pytestmark = pytest.mark.integration


@pytest.fixture
def postgres_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set; PostgreSQL integration test skipped")
    if not url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        pytest.skip("DATABASE_URL is not a PostgreSQL URL")
    return url


def test_postgres_ingest_duplicate_aggregation_and_export(postgres_url: str) -> None:
    run_migrations(postgres_url)
    settings = AppConfig(
        service_name="inference-usage-metering-pg-test",
        environment="test",
        database=DatabaseSettings(url=postgres_url),
        auth=AuthSettings(
            argon2_time_cost=1,
            argon2_memory_kib=8192,
            argon2_parallelism=1,
            argon2_hash_len=16,
            argon2_salt_len=8,
            last_used_update_seconds=0,
        ),
        aggregation=AggregationSettings(default_page_size=10, max_page_size=50),
        rate_limit=RateLimitSettings(enabled=False),
    )

    suffix = secrets.token_hex(4)
    tenant = f"tenant_pg{suffix}"
    engine = create_db_engine(settings.database)
    try:
        verify_schema(engine)
        factory = create_session_factory(engine)
        with factory() as session:
            ingest = create_api_key(
                session,
                tenant_id=tenant,
                scope="ingest",
                settings=settings.auth,
            )
            read = create_api_key(
                session,
                tenant_id=tenant,
                scope="read",
                settings=settings.auth,
            )
            session.commit()
            ingest_key, read_key = ingest.plaintext, read.plaintext
    finally:
        engine.dispose()

    started = utcnow().replace(microsecond=0) - timedelta(minutes=2)
    event = {
        "event_id": f"evt_{secrets.token_hex(16)}",
        "tenant_id": tenant,
        "model": "chat",
        "input_tokens": 11,
        "output_tokens": 12,
        "total_tokens": 23,
        "started_at": format_datetime(started),
        "completed_at": format_datetime(started + timedelta(seconds=1)),
        "duration_ms": 1000,
        "status": "success",
        "usage_status": "available",
        "metadata": {"runtime": "postgres-integration"},
    }

    try:
        with TestClient(create_app(settings)) as client:
            first = client.post(
                "/v1/events",
                json=event,
                headers={"Authorization": f"Bearer {ingest_key}"},
            )
            assert first.status_code == 201, first.text
            assert first.json()["duplicate"] is False

            duplicate = client.post(
                "/v1/events",
                json=event,
                headers={"Authorization": f"Bearer {ingest_key}"},
            )
            assert duplicate.status_code == 200
            assert duplicate.json()["duplicate"] is True

            usage = client.get(
                "/v1/usage", headers={"Authorization": f"Bearer {read_key}"}
            )
            assert usage.status_code == 200
            assert usage.json()["totals"]["requests"] == 1
            assert usage.json()["totals"]["total_tokens"] == 23

            daily = client.get(
                "/v1/usage/daily", headers={"Authorization": f"Bearer {read_key}"}
            )
            assert daily.status_code == 200
            assert sum(row["requests"] for row in daily.json()["data"]) == 1

            export = client.get(
                "/v1/usage/export",
                params={"format": "json"},
                headers={"Authorization": f"Bearer {read_key}"},
            )
            assert export.status_code == 200
            assert export.headers["x-export-rows"] == "1"
    finally:
        cleanup_engine = create_db_engine(settings.database)
        try:
            cleanup_factory = create_session_factory(cleanup_engine)
            with cleanup_factory() as session:
                session.execute(delete(UsageEvent).where(UsageEvent.tenant_id == tenant))
                session.execute(delete(ApiKey).where(ApiKey.tenant_id == tenant))
                session.execute(delete(AuditEvent).where(AuditEvent.tenant_id == tenant))
                session.commit()
        finally:
            cleanup_engine.dispose()