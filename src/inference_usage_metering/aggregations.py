"""SQL aggregation for totals and time/dimension groupings.

Rules (also documented in ``docs/aggregations.md``):

* Intervals use UTC and are half-open: ``started_at >= start`` and
  ``started_at < end``.
* ``requests`` counts every stored event.
* Token totals include successful events only. Failed, cancelled, and partial
  events contribute to request/status counts but never to successful tokens.
* Missing usage stays NULL. A SUM over no known values is returned as NULL, not
  silently coerced to zero.
* ``usage_coverage`` is ``usage_status=available`` events divided by requests.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Select, case, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from .auth import Principal
from .config import AppConfig
from .errors import APIError
from .ids import KEY_ID_RE, TENANT_ID_RE
from .models import UsageEvent
from .timeutils import ensure_utc, format_datetime, utcnow

STATUSES = ("success", "failed", "cancelled", "partial")
GROUP_DIMENSIONS = ("tenant_id", "model", "api_key_id", "status")
Granularity = Literal["none", "day", "month"]

TOKEN_ACCOUNTING_NOTE = (
    "Token totals count successful events only; failed/cancelled/partial events "
    "are included in request counts but not successful-token totals. NULL means "
    "no known token values meet the rule; it does not mean zero."
)
COVERAGE_NOTE = (
    "usage_coverage = events with usage_status=available / requests in the filtered window."
)


@dataclass(frozen=True)
class QueryFilters:
    tenant_id: str | None
    model: str | None
    api_key_id: str | None
    status: str | None
    start: datetime
    end: datetime
    group_by: tuple[str, ...] = ()


def _invalid(code: str, message: str) -> APIError:
    return APIError(422, code, message)


def _as_utc(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        return ensure_utc(value, field=field)
    except ValueError as exc:
        raise _invalid("invalid_time_range", str(exc)) from exc


def normalize_group_by(value: str | None) -> tuple[str, ...]:
    if value is None or not value.strip():
        return ()
    requested = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [part for part in requested if part not in GROUP_DIMENSIONS]
    if unknown:
        raise _invalid(
            "invalid_group_by",
            "group_by entries must be one of: " + ", ".join(GROUP_DIMENSIONS),
        )
    return tuple(dimension for dimension in GROUP_DIMENSIONS if dimension in requested)


def resolve_filters(
    principal: Principal,
    settings: AppConfig,
    *,
    tenant_id: str | None = None,
    model: str | None = None,
    api_key_id: str | None = None,
    status: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    group_by: str | None = None,
) -> QueryFilters:
    if principal.scope == "admin":
        effective_tenant = tenant_id.strip() if tenant_id else None
    else:
        if tenant_id and tenant_id.strip() != principal.tenant_id:
            raise APIError(
                403,
                "tenant_mismatch",
                "A tenant-scoped key cannot query a different tenant.",
                error_type="permission_error",
            )
        effective_tenant = principal.tenant_id

    if effective_tenant is not None and not TENANT_ID_RE.fullmatch(effective_tenant):
        raise _invalid("invalid_tenant_id", "tenant_id must match tenant_<lowercase slug>")

    effective_model = model.strip() if model else None
    if effective_model is not None:
        if not effective_model or len(effective_model) > 200:
            raise _invalid("invalid_model", "model filter must be 1-200 characters")
        if any(ord(character) < 32 for character in effective_model):
            raise _invalid("invalid_model", "model filter must not contain control characters")

    effective_key = api_key_id.strip() if api_key_id else None
    if effective_key is not None and not KEY_ID_RE.fullmatch(effective_key):
        raise _invalid("invalid_api_key_id", "api_key_id must match key_<32 lowercase hex>")

    effective_status = status.strip() if status else None
    if effective_status is not None and effective_status not in STATUSES:
        raise _invalid("invalid_status", "status must be success, failed, cancelled, or partial")

    now = utcnow()
    end_utc = _as_utc(end, "end") or now
    start_utc = _as_utc(start, "start") or (
        end_utc - timedelta(days=settings.aggregation.default_window_days)
    )
    if end_utc <= start_utc:
        raise _invalid("invalid_time_range", "end must be greater than start")

    return QueryFilters(
        tenant_id=effective_tenant,
        model=effective_model,
        api_key_id=effective_key,
        status=effective_status,
        start=start_utc,
        end=end_utc,
        group_by=normalize_group_by(group_by),
    )


def apply_filters(stmt: Select[Any], filters: QueryFilters) -> Select[Any]:
    stmt = stmt.where(
        UsageEvent.started_at >= filters.start,
        UsageEvent.started_at < filters.end,
    )
    if filters.tenant_id is not None:
        stmt = stmt.where(UsageEvent.tenant_id == filters.tenant_id)
    if filters.model is not None:
        stmt = stmt.where(UsageEvent.model == filters.model)
    if filters.api_key_id is not None:
        stmt = stmt.where(UsageEvent.api_key_id == filters.api_key_id)
    if filters.status is not None:
        stmt = stmt.where(UsageEvent.status == filters.status)
    return stmt


def _count_if(condition: ColumnElement[bool]) -> ColumnElement[int]:
    return func.count(case((condition, 1), else_=None))


def _metric_columns() -> list[ColumnElement[Any]]:
    return [
        func.count().label("requests"),
        _count_if(UsageEvent.status == "success").label("successful"),
        _count_if(UsageEvent.status == "failed").label("failed"),
        _count_if(UsageEvent.status == "cancelled").label("cancelled"),
        _count_if(UsageEvent.status == "partial").label("partial"),
        func.sum(
            case((UsageEvent.status == "success", UsageEvent.input_tokens), else_=None)
        ).label("input_tokens"),
        func.sum(
            case((UsageEvent.status == "success", UsageEvent.output_tokens), else_=None)
        ).label("output_tokens"),
        func.sum(
            case((UsageEvent.status == "success", UsageEvent.total_tokens), else_=None)
        ).label("total_tokens"),
        func.sum(UsageEvent.duration_ms).label("duration_ms_sum"),
        func.avg(UsageEvent.duration_ms).label("duration_ms_avg"),
        _count_if(UsageEvent.usage_status == "available").label("available_usage_events"),
        _count_if(UsageEvent.usage_status == "partial").label("partial_usage_events"),
        _count_if(UsageEvent.usage_status == "unavailable").label("unavailable_usage_events"),
    ]


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _row_metrics(row: Any) -> dict[str, Any]:
    requests = int(row["requests"] or 0)
    available = int(row["available_usage_events"] or 0)
    duration_avg = row["duration_ms_avg"]
    return {
        "requests": requests,
        "successful": int(row["successful"] or 0),
        "failed": int(row["failed"] or 0),
        "cancelled": int(row["cancelled"] or 0),
        "partial": int(row["partial"] or 0),
        "input_tokens": _optional_int(row["input_tokens"]),
        "output_tokens": _optional_int(row["output_tokens"]),
        "total_tokens": _optional_int(row["total_tokens"]),
        "duration_ms_sum": _optional_int(row["duration_ms_sum"]),
        "duration_ms_avg": round(float(duration_avg), 3) if duration_avg is not None else None,
        "usage_coverage": round(available / requests, 6) if requests else 0.0,
        "available_usage_events": available,
        "partial_usage_events": int(row["partial_usage_events"] or 0),
        "unavailable_usage_events": int(row["unavailable_usage_events"] or 0),
    }


def totals(session: Session, filters: QueryFilters) -> dict[str, Any]:
    stmt = apply_filters(select(*_metric_columns()).select_from(UsageEvent), filters)
    row = session.execute(stmt).mappings().one()
    return _row_metrics(row)


def _period_expression(
    session: Session,
    granularity: Literal["day", "month"],
) -> tuple[ColumnElement[Any], str]:
    dialect = session.get_bind().dialect.name
    if granularity == "day":
        if dialect == "sqlite":
            return func.strftime("%Y-%m-%d", UsageEvent.started_at), "date"
        if dialect == "postgresql":
            return (
                func.to_char(func.date_trunc("day", UsageEvent.started_at), "YYYY-MM-DD"),
                "date",
            )
    if granularity == "month":
        if dialect == "sqlite":
            return func.strftime("%Y-%m", UsageEvent.started_at), "month"
        if dialect == "postgresql":
            return (
                func.to_char(func.date_trunc("month", UsageEvent.started_at), "YYYY-MM"),
                "month",
            )
    raise RuntimeError(f"unsupported database dialect for aggregation: {dialect}")


def grouped_rows(
    session: Session,
    filters: QueryFilters,
    *,
    granularity: Literal["day", "month"] | None = None,
    group_by: tuple[str, ...] = (),
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    selected: list[ColumnElement[Any]] = []
    group_expressions: list[ColumnElement[Any]] = []
    order_expressions: list[ColumnElement[Any]] = []
    period_key: str | None = None

    if granularity is not None:
        expression, period_key = _period_expression(session, granularity)
        selected.append(expression.label(period_key))
        group_expressions.append(expression)
        order_expressions.append(expression)

    for dimension in group_by:
        column = getattr(UsageEvent, dimension)
        selected.append(column.label(dimension))
        group_expressions.append(column)
        order_expressions.append(column)

    selected.extend(_metric_columns())
    stmt = select(*selected).select_from(UsageEvent)
    stmt = apply_filters(stmt, filters)
    if group_expressions:
        stmt = stmt.group_by(*group_expressions)
        stmt = stmt.order_by(*order_expressions)
    else:
        stmt = stmt.order_by(func.min(UsageEvent.event_id))
    stmt = stmt.limit(limit + 1).offset(offset)

    rows = session.execute(stmt).mappings().all()
    has_more = len(rows) > limit
    result: list[dict[str, Any]] = []
    for row in rows[:limit]:
        payload: dict[str, Any] = {}
        if period_key is not None:
            payload[period_key] = row[period_key]
        for dimension in group_by:
            payload[dimension] = row[dimension]
        payload.update(_row_metrics(row))
        result.append(payload)
    return result, has_more


def validate_page(settings: AppConfig, limit: int, offset: int) -> None:
    if limit < 1:
        raise _invalid("invalid_limit", "limit must be at least 1")
    if limit > settings.aggregation.max_page_size:
        raise _invalid(
            "limit_too_large",
            f"limit exceeds the configured maximum of {settings.aggregation.max_page_size}",
        )
    if offset < 0:
        raise _invalid("invalid_offset", "offset must be non-negative")


def build_meta(
    filters: QueryFilters,
    *,
    granularity: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    has_more: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "start": format_datetime(filters.start),
        "end": format_datetime(filters.end),
        "tenant_id": filters.tenant_id,
        "model": filters.model,
        "api_key_id": filters.api_key_id,
        "status": filters.status,
        "granularity": granularity or "none",
        "group_by": list(filters.group_by),
        "token_accounting": TOKEN_ACCOUNTING_NOTE,
        "usage_coverage_definition": COVERAGE_NOTE,
    }
    if limit is not None:
        meta["limit"] = limit
    if offset is not None:
        meta["offset"] = offset
    if has_more is not None:
        meta["has_more"] = has_more
    if extra:
        meta.update(extra)
    return meta