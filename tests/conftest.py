from __future__ import annotations

import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette\.testclient`.*")

from fastapi.testclient import TestClient  # noqa: E402

from inference_usage_metering.app import create_app  # noqa: E402
from inference_usage_metering.config import (  # noqa: E402
    AggregationSettings,
    AppConfig,
    AuthSettings,
    DatabaseSettings,
    IngestionSettings,
    LoggingSettings,
    RateLimitSettings,
    RetentionSettings,
    ServerSettings,
)
from inference_usage_metering.db import (  # noqa: E402
    create_db_engine,
    create_session_factory,
    run_migrations,
)
from inference_usage_metering.ids import new_event_id  # noqa: E402
from inference_usage_metering.security import create_api_key  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> AppConfig:
    database_path = tmp_path / "metering.db"
    return AppConfig(
        service_name="inference-usage-metering-test",
        environment="test",
        database=DatabaseSettings(
            url=f"sqlite:///{database_path}",
            pool_timeout_seconds=5,
        ),
        server=ServerSettings(max_body_bytes=4096, docs_enabled=True),
        ingestion=IngestionSettings(
            max_batch_size=5,
            max_metadata_bytes=512,
        ),
        auth=AuthSettings(
            argon2_time_cost=1,
            argon2_memory_kib=8192,
            argon2_parallelism=1,
            argon2_hash_len=16,
            argon2_salt_len=8,
            last_used_update_seconds=0,
        ),
        aggregation=AggregationSettings(
            default_page_size=10,
            max_page_size=50,
            max_export_rows=100,
            export_chunk_size=2,
        ),
        retention=RetentionSettings(days=90, batch_size=2),
        rate_limit=RateLimitSettings(enabled=False),
        logging=LoggingSettings(level="warning", format="json"),
    )


@pytest.fixture
def database(settings: AppConfig) -> str:
    run_migrations(settings.database.url)
    return settings.database.url


@pytest.fixture
def keys(settings: AppConfig, database: str) -> dict[str, str]:
    engine = create_db_engine(settings.database)
    factory = create_session_factory(engine)
    keys: dict[str, str] = {}
    try:
        with factory() as session:
            definitions = [
                ("admin", "tenant_platform", "admin"),
                ("acme_ingest", "tenant_acme", "ingest"),
                ("acme_read", "tenant_acme", "read"),
                ("globex_ingest", "tenant_globex", "ingest"),
                ("globex_read", "tenant_globex", "read"),
            ]
            for name, tenant_id, scope in definitions:
                created = create_api_key(
                    session,
                    tenant_id=tenant_id,
                    scope=scope,
                    settings=settings.auth,
                    label=name,
                )
                keys[f"{name}_key"] = created.plaintext
                keys[f"{name}_id"] = created.record.key_id
            session.commit()
    finally:
        engine.dispose()
    return keys


@pytest.fixture
def auth() -> Callable[[str], dict[str, str]]:
    def headers(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    return headers


@pytest.fixture
def client(settings: AppConfig, keys: dict[str, str]) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def make_client(settings: AppConfig, keys: dict[str, str]) -> Callable[[AppConfig], TestClient]:
    def factory(custom: AppConfig | None = None) -> TestClient:
        return TestClient(create_app(custom or settings))

    return factory


@pytest.fixture
def db_session(settings: AppConfig, database: str) -> Iterator[Any]:
    engine = create_db_engine(settings.database)
    factory = create_session_factory(engine)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


@pytest.fixture
def event_factory() -> Callable[..., dict[str, Any]]:
    def factory(**overrides: Any) -> dict[str, Any]:
        started = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)
        completed = started + timedelta(seconds=2)
        payload: dict[str, Any] = {
            "event_id": new_event_id(),
            "request_id": None,
            "tenant_id": "tenant_acme",
            "model": "chat",
            "input_tokens": 10,
            "output_tokens": 20,
            "total_tokens": 30,
            "started_at": started.isoformat().replace("+00:00", "Z"),
            "completed_at": completed.isoformat().replace("+00:00", "Z"),
            "duration_ms": 2000,
            "status": "success",
            "runtime": "vllm",
            "gpu_node": "gpu-01",
            "usage_status": "available",
            "metadata": {"route": "test"},
        }
        payload.update(overrides)
        return payload

    return factory


@pytest.fixture
def post_event(
    client: TestClient,
    auth: Callable[[str], dict[str, str]],
) -> Callable[..., Any]:
    def post(key: str, payload: dict[str, Any], expected: int = 201) -> Any:
        response = client.post("/v1/events", json=payload, headers=auth(key))
        assert response.status_code == expected, response.text
        return response

    return post