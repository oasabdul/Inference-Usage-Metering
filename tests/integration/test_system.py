from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from inference_usage_metering.app import create_app
from inference_usage_metering.config import AppConfig
from inference_usage_metering.db import (
    SchemaMigrationError,
    create_db_engine,
    current_revision,
    head_revision,
    run_migrations,
    verify_schema,
)


def test_health_ready_and_metrics(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {
        "status": "ok",
        "service": "inference-usage-metering-test",
        "version": "0.1.0",
    }
    assert health.headers["x-request-id"].startswith("req_")

    ready = client.get("/ready")
    assert ready.status_code == 200
    payload = ready.json()
    assert payload["status"] == "ok"
    assert payload["checks"]["database"]["status"] == "ok"
    assert payload["checks"]["migrations"]["status"] == "ok"

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "pai_metering_http_requests_total" in metrics.text


def test_migrations_create_expected_schema(settings: AppConfig, tmp_path: Path) -> None:
    database = tmp_path / "schema.db"
    url = f"sqlite:///{database}"
    run_migrations(url)
    engine = create_db_engine(settings.database.model_copy(update={"url": url}))
    try:
        assert verify_schema(engine) == head_revision() == "0001_initial"
        assert current_revision(engine) == "0001_initial"
        tables = set(inspect(engine).get_table_names())
        assert {"api_keys", "usage_events", "audit_events", "alembic_version"} <= tables
        indexes = {index["name"] for index in inspect(engine).get_indexes("usage_events")}
        assert {
            "ix_usage_events_tenant_started",
            "ix_usage_events_model_started",
            "ix_usage_events_api_key_started",
        } <= indexes
        assert "metadata" in {column["name"] for column in inspect(engine).get_columns("usage_events")}
        assert "prompt" not in {
            column["name"] for column in inspect(engine).get_columns("usage_events")
        }
    finally:
        engine.dispose()


def test_unmigrated_database_fails_startup(
    settings: AppConfig, tmp_path: Path
) -> None:
    unmigrated = settings.model_copy(deep=True)
    unmigrated.database.url = f"sqlite:///{tmp_path / 'unmigrated.db'}"
    with pytest.raises(SchemaMigrationError, match="not migrated"):
        with TestClient(create_app(unmigrated)):
            pass


def test_verify_schema_rejects_empty_database(settings: AppConfig, tmp_path: Path) -> None:
    engine = create_db_engine(
        settings.database.model_copy(update={"url": f"sqlite:///{tmp_path / 'empty.db'}"})
    )
    try:
        with pytest.raises(SchemaMigrationError):
            verify_schema(engine)
    finally:
        engine.dispose()


def test_ready_reports_database_unavailable(
    settings: AppConfig, tmp_path: Path
) -> None:
    broken = settings.model_copy(deep=True)
    broken.database.url = f"sqlite:///{tmp_path / 'missing-dir' / 'db.sqlite'}"
    app = create_app(broken, check_migrations=False)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        ready = client.get("/ready")
        assert ready.status_code == 503
        assert ready.json()["status"] == "error"
        assert ready.json()["checks"]["database"]["status"] == "error"

        response = client.get(
            "/v1/usage",
            headers={"Authorization": "Bearer key_" + "0" * 32 + "." + "x" * 32},
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] in {
            "database_unavailable",
            "internal_error",
        }


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["error"]["request_id"].startswith("req_")