from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from inference_usage_metering.aggregations import (
    QueryFilters,
    grouped_rows,
    resolve_filters,
    totals,
    validate_page,
)
from inference_usage_metering.auth import Principal
from inference_usage_metering.config import AppConfig
from inference_usage_metering.errors import APIError
from inference_usage_metering.ids import new_event_id
from inference_usage_metering.models import UsageEvent
from inference_usage_metering.timeutils import utcnow


def _store(
    session: Session,
    *,
    started_at: datetime,
    tenant_id: str = "tenant_acme",
    model: str = "chat",
    status: str = "success",
    usage_status: str = "available",
    tokens: tuple[int | None, int | None, int | None] = (10, 20, 30),
    duration_ms: int | None = 1000,
    api_key_id: str = "key_" + "a" * 32,
) -> UsageEvent:
    event = UsageEvent(
        event_id=new_event_id(),
        request_id=None,
        tenant_id=tenant_id,
        api_key_id=api_key_id,
        model=model,
        input_tokens=tokens[0],
        output_tokens=tokens[1],
        total_tokens=tokens[2],
        started_at=started_at,
        completed_at=started_at + timedelta(seconds=1),
        duration_ms=duration_ms,
        status=status,
        runtime="vllm",
        gpu_node="gpu-01",
        usage_status=usage_status,
        event_metadata={},
        received_at=utcnow(),
    )
    session.add(event)
    return event


def _filters(start: datetime, end: datetime, **kwargs: Any) -> QueryFilters:
    defaults: dict[str, Any] = {
        "tenant_id": None,
        "model": None,
        "api_key_id": None,
        "status": None,
        "start": start,
        "end": end,
    }
    defaults.update(kwargs)
    return QueryFilters(**defaults)


def test_totals_status_and_token_rules(settings: AppConfig, db_session: Session) -> None:
    base = utcnow() - timedelta(days=1)
    _store(db_session, started_at=base, status="success", tokens=(10, 20, 30))
    _store(db_session, started_at=base, status="failed", tokens=(5, 5, 10))
    _store(db_session, started_at=base, status="partial", usage_status="partial", tokens=(50, None, None))
    _store(
        db_session,
        started_at=base,
        status="cancelled",
        usage_status="unavailable",
        tokens=(None, None, None),
        duration_ms=None,
    )
    db_session.commit()

    result = totals(
        db_session,
        _filters(base - timedelta(hours=1), base + timedelta(hours=1)),
    )
    assert result["requests"] == 4
    assert result["successful"] == 1
    assert result["failed"] == 1
    assert result["partial"] == 1
    assert result["cancelled"] == 1
    assert result["input_tokens"] == 10
    assert result["output_tokens"] == 20
    assert result["total_tokens"] == 30
    assert result["usage_coverage"] == 0.5
    assert result["available_usage_events"] == 2
    assert result["partial_usage_events"] == 1
    assert result["unavailable_usage_events"] == 1
    assert result["duration_ms_sum"] == 3000
    assert result["duration_ms_avg"] == 1000.0


def test_missing_token_values_are_not_coerced_to_zero(
    settings: AppConfig, db_session: Session
) -> None:
    base = utcnow() - timedelta(hours=1)
    _store(db_session, started_at=base, status="failed", tokens=(5, 5, 10))
    db_session.commit()
    result = totals(db_session, _filters(base - timedelta(hours=1), base + timedelta(hours=1)))
    assert result["failed"] == 1
    assert result["input_tokens"] is None
    assert result["output_tokens"] is None
    assert result["total_tokens"] is None
    assert result["usage_coverage"] == 1.0


def test_daily_grouping_and_half_open_interval(db_session: Session) -> None:
    day_one = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    day_two = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    _store(db_session, started_at=day_one, model="chat")
    _store(db_session, started_at=day_two, model="chat", tokens=(40, 50, 90))
    _store(db_session, started_at=day_two, model="embed", status="failed", tokens=(1, 2, 3))
    db_session.commit()

    filters = _filters(datetime(2026, 11, 26, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC))
    rows, has_more = grouped_rows(db_session, filters, granularity="day", limit=10)
    assert not has_more
    assert [row["date"] for row in rows] == ["2026-11-26", "2026-11-27"]
    assert rows[0]["requests"] == 1
    assert rows[1]["requests"] == 2
    assert rows[1]["successful"] == 1
    assert rows[1]["total_tokens"] == 90

    exact = _filters(day_two, day_two)
    rows, _ = grouped_rows(db_session, exact, granularity="day", limit=10)
    assert rows == []


def test_monthly_and_status_grouping(db_session: Session) -> None:
    _store(
        db_session,
        started_at=datetime(2026, 11, 30, 23, 0, tzinfo=UTC),
        status="success",
    )
    _store(
        db_session,
        started_at=datetime(2026, 12, 1, 1, 0, tzinfo=UTC),
        status="failed",
    )
    db_session.commit()
    filters = _filters(
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
        group_by=("status",),
    )
    rows, _ = grouped_rows(
        db_session, filters, granularity="month", group_by=filters.group_by, limit=10
    )
    assert {(row["month"], row["status"]) for row in rows} == {
        ("2026-11", "success"),
        ("2026-12", "failed"),
    }


def test_api_key_grouping(db_session: Session) -> None:
    base = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    key_one = "key_" + "1" * 32
    key_two = "key_" + "2" * 32
    _store(db_session, started_at=base, api_key_id=key_one, status="success", tokens=(10, 20, 30))
    _store(db_session, started_at=base, api_key_id=key_one, status="failed", tokens=(5, 5, 10))
    _store(
        db_session,
        started_at=base,
        api_key_id=key_two,
        status="cancelled",
        usage_status="unavailable",
        tokens=(None, None, None),
    )
    db_session.commit()

    filters = _filters(datetime(2026, 11, 25, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC))
    rows, has_more = grouped_rows(db_session, filters, group_by=("api_key_id",), limit=10)
    assert not has_more
    by_key = {row["api_key_id"]: row for row in rows}
    assert set(by_key) == {key_one, key_two}
    assert by_key[key_one]["requests"] == 2
    assert by_key[key_one]["successful"] == 1
    assert by_key[key_one]["failed"] == 1
    assert by_key[key_one]["input_tokens"] == 10
    assert by_key[key_one]["total_tokens"] == 30
    assert by_key[key_one]["usage_coverage"] == 1.0
    assert by_key[key_two]["requests"] == 1
    assert by_key[key_two]["cancelled"] == 1
    assert by_key[key_two]["input_tokens"] is None
    assert by_key[key_two]["usage_coverage"] == 0.0


def test_model_and_tenant_grouping(db_session: Session) -> None:
    base = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    _store(db_session, started_at=base, model="chat", tenant_id="tenant_acme")
    _store(db_session, started_at=base, model="chat", tenant_id="tenant_globex")
    _store(db_session, started_at=base, model="embed", tenant_id="tenant_globex")
    db_session.commit()
    filters = _filters(datetime(2026, 11, 25, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC))
    models, _ = grouped_rows(db_session, filters, group_by=("model",), limit=10)
    assert {row["model"]: row["requests"] for row in models} == {"chat": 2, "embed": 1}
    customers, _ = grouped_rows(db_session, filters, group_by=("tenant_id",), limit=10)
    assert {row["tenant_id"]: row["requests"] for row in customers} == {
        "tenant_acme": 1,
        "tenant_globex": 2,
    }


def test_pagination(settings: AppConfig, db_session: Session) -> None:
    base = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
    for model in ("a", "b", "c"):
        _store(db_session, started_at=base, model=model)
    db_session.commit()
    filters = _filters(datetime(2026, 11, 25, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC))
    first, has_more = grouped_rows(db_session, filters, group_by=("model",), limit=2)
    second, has_more_second = grouped_rows(
        db_session, filters, group_by=("model",), limit=2, offset=2
    )
    assert len(first) == 2 and has_more
    assert len(second) == 1 and not has_more_second
    with pytest.raises(APIError):
        validate_page(settings, settings.aggregation.max_page_size + 1, 0)


def test_resolve_filters_enforces_tenant_scope(settings: AppConfig) -> None:
    read = Principal(key_id="key_" + "a" * 32, tenant_id="tenant_acme", scope="read")
    admin = Principal(key_id="key_" + "b" * 32, tenant_id="tenant_platform", scope="admin")

    filters = resolve_filters(read, settings, tenant_id="tenant_acme")
    assert filters.tenant_id == "tenant_acme"
    with pytest.raises(APIError) as excinfo:
        resolve_filters(read, settings, tenant_id="tenant_globex")
    assert excinfo.value.status_code == 403

    assert resolve_filters(admin, settings, tenant_id="tenant_globex").tenant_id == "tenant_globex"
    assert resolve_filters(admin, settings).tenant_id is None

    with pytest.raises(APIError, match="status"):
        resolve_filters(read, settings, status="unknown")
    with pytest.raises(APIError, match="group_by"):
        resolve_filters(read, settings, group_by="month")
    with pytest.raises(APIError, match="end must be greater"):
        start = utcnow()
        resolve_filters(read, settings, start=start, end=start)