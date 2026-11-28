"""Versioned HTTP routes."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import metrics
from .aggregations import (
    QueryFilters,
    build_meta,
    grouped_rows,
    resolve_filters,
    totals,
    validate_page,
)
from .auth import Principal
from .config import AppConfig
from .deps import get_session, get_settings
from .errors import APIError
from .exports import (
    count_export_rows,
    csv_chunks,
    export_filename,
    json_chunks,
)
from .ids import EVENT_ID_RE, TENANT_ID_RE
from .ingest import ingest_batch, ingest_event
from .models import ApiKey, UsageEvent
from .ratelimit import admin_access, ingest_access, read_access
from .retention import retention_cutoff, run_retention
from .schemas import BatchIn, KeyCreateIn, RetentionRequest
from .security import (
    KEY_SHOWN_ONCE_WARNING,
    add_audit_event,
    api_key_to_dict,
    create_api_key,
    revoke_api_key,
)
from .serialization import event_to_dict

logger = logging.getLogger(__name__)

router = APIRouter()

SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[AppConfig, Depends(get_settings)]
IngestPrincipal = Annotated[Principal, Depends(ingest_access)]
ReadPrincipal = Annotated[Principal, Depends(read_access)]
AdminPrincipal = Annotated[Principal, Depends(admin_access)]


def _page(
    settings: AppConfig,
    limit: int | None,
    offset: int,
) -> tuple[int, int]:
    page_limit = limit if limit is not None else settings.aggregation.default_page_size
    validate_page(settings, page_limit, offset)
    return page_limit, offset


def _invalid(code: str, message: str) -> APIError:
    return APIError(422, code, message)


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


@router.post("/v1/events", tags=["ingestion"], status_code=201)
def ingest_single(
    payload: Annotated[dict[str, Any], Body(...)],
    principal: IngestPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> JSONResponse:
    result = ingest_event(session, payload, principal=principal, settings=settings)
    return JSONResponse(status_code=result.status_code, content=result.to_dict())


@router.post("/v1/events/batch", tags=["ingestion"], status_code=201)
def ingest_batch_route(
    payload: Annotated[BatchIn, Body(...)],
    principal: IngestPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> JSONResponse:
    if not payload.events:
        raise _invalid("empty_batch", "Batch must contain at least one event.")
    if len(payload.events) > settings.ingestion.max_batch_size:
        raise APIError(
            422,
            "batch_too_large",
            f"Batch exceeds the configured maximum of {settings.ingestion.max_batch_size} events.",
        )
    atomic = payload.atomic if payload.atomic is not None else settings.ingestion.atomic_batch
    result = ingest_batch(
        session,
        payload.events,
        principal=principal,
        settings=settings,
        atomic=atomic,
    )
    content = result.to_dict()
    content["atomic"] = atomic
    return JSONResponse(status_code=result.status_code, content=content)


@router.get("/v1/events/{event_id}", tags=["ingestion"])
def get_event(
    event_id: str,
    principal: ReadPrincipal,
    session: SessionDep,
) -> dict[str, Any]:
    if not EVENT_ID_RE.fullmatch(event_id):
        raise _invalid("invalid_event_id", "event_id must match evt_<32 lowercase hex>")
    stmt = select(UsageEvent).where(UsageEvent.event_id == event_id)
    if principal.scope != "admin":
        stmt = stmt.where(UsageEvent.tenant_id == principal.tenant_id)
    event = session.scalar(stmt)
    if event is None:
        raise APIError(404, "event_not_found", "Usage event not found.", error_type="not_found_error")
    return event_to_dict(event)


# ---------------------------------------------------------------------------
# Usage queries
# ---------------------------------------------------------------------------


def _usage_filters(
    principal: Principal,
    settings: AppConfig,
    *,
    tenant_id: str | None,
    model: str | None,
    api_key_id: str | None,
    status: str | None,
    start: datetime | None,
    end: datetime | None,
    group_by: str | None,
) -> QueryFilters:
    return resolve_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=group_by,
    )


@router.get("/v1/usage", tags=["usage"])
def usage_summary(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    granularity: str = Query(default="none"),
    group_by: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    normalized_granularity = granularity.strip().lower()
    if normalized_granularity not in {"none", "day", "month"}:
        raise _invalid("invalid_granularity", "granularity must be none, day, or month")

    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=group_by,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    summary = totals(session, filters)

    if normalized_granularity == "none" and not filters.group_by:
        return {
            "totals": summary,
            "series": [],
            "meta": build_meta(
                filters,
                granularity="none",
                limit=page_limit,
                offset=page_offset,
                has_more=False,
            ),
        }

    if normalized_granularity == "none":
        series, has_more = grouped_rows(
            session,
            filters,
            granularity=None,
            group_by=filters.group_by,
            limit=page_limit,
            offset=page_offset,
        )
    else:
        series, has_more = grouped_rows(
            session,
            filters,
            granularity=normalized_granularity,  # type: ignore[arg-type]
            group_by=filters.group_by,
            limit=page_limit,
            offset=page_offset,
        )
    return {
        "totals": summary,
        "series": series,
        "meta": build_meta(
            filters,
            granularity=normalized_granularity,
            limit=page_limit,
            offset=page_offset,
            has_more=has_more,
        ),
    }


@router.get("/v1/usage/daily", tags=["usage"])
def usage_daily(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    group_by: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=group_by,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    rows, has_more = grouped_rows(
        session,
        filters,
        granularity="day",
        group_by=filters.group_by,
        limit=page_limit,
        offset=page_offset,
    )
    return {
        "data": rows,
        "meta": build_meta(
            filters,
            granularity="day",
            limit=page_limit,
            offset=page_offset,
            has_more=has_more,
        ),
    }


@router.get("/v1/usage/monthly", tags=["usage"])
def usage_monthly(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    group_by: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=group_by,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    rows, has_more = grouped_rows(
        session,
        filters,
        granularity="month",
        group_by=filters.group_by,
        limit=page_limit,
        offset=page_offset,
    )
    return {
        "data": rows,
        "meta": build_meta(
            filters,
            granularity="month",
            limit=page_limit,
            offset=page_offset,
            has_more=has_more,
        ),
    }


@router.get("/v1/usage/models", tags=["usage"])
def usage_models(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=None,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    rows, has_more = grouped_rows(
        session,
        filters,
        granularity=None,
        group_by=("model",),
        limit=page_limit,
        offset=page_offset,
    )
    meta = build_meta(
        filters,
        granularity="none",
        limit=page_limit,
        offset=page_offset,
        has_more=has_more,
        extra={"grouped_by": ["model"]},
    )
    return {"data": rows, "meta": meta}


@router.get("/v1/usage/keys", tags=["usage"])
def usage_keys(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=None,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    rows, has_more = grouped_rows(
        session,
        filters,
        granularity=None,
        group_by=("api_key_id",),
        limit=page_limit,
        offset=page_offset,
    )
    meta = build_meta(
        filters,
        granularity="none",
        limit=page_limit,
        offset=page_offset,
        has_more=has_more,
        extra={"grouped_by": ["api_key_id"]},
    )
    return {"data": rows, "meta": meta}


@router.get("/v1/usage/customers", tags=["usage"])
def usage_customers(
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=None,
    )
    page_limit, page_offset = _page(settings, limit, offset)
    rows, has_more = grouped_rows(
        session,
        filters,
        granularity=None,
        group_by=("tenant_id",),
        limit=page_limit,
        offset=page_offset,
    )
    meta = build_meta(
        filters,
        granularity="none",
        limit=page_limit,
        offset=page_offset,
        has_more=has_more,
        extra={"grouped_by": ["tenant_id"]},
    )
    return {"data": rows, "meta": meta}


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


@router.get("/v1/usage/export", tags=["exports"])
def export_usage(
    request: Request,
    principal: ReadPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    export_format: Literal["csv", "json"] = Query(default="csv", alias="format"),
    tenant_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    api_key_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
) -> StreamingResponse:
    filters = _usage_filters(
        principal,
        settings,
        tenant_id=tenant_id,
        model=model,
        api_key_id=api_key_id,
        status=status,
        start=start,
        end=end,
        group_by=None,
    )
    count = count_export_rows(session, filters)
    if count > settings.aggregation.max_export_rows:
        raise APIError(
            422,
            "export_too_large",
            f"Export would contain {count} rows, above the configured maximum of "
            f"{settings.aggregation.max_export_rows}; narrow the range.",
        )

    metrics.EXPORTS.labels(format=export_format).inc()
    filename = export_filename(export_format)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Export-Rows": str(count),
    }
    session_factory = request.app.state.session_factory

    if export_format == "csv":
        stream = csv_chunks(
            session_factory, filters, chunk_size=settings.aggregation.export_chunk_size
        )
        media_type = "text/csv; charset=utf-8"
    else:
        stream = json_chunks(
            session_factory,
            filters,
            count=count,
            chunk_size=settings.aggregation.export_chunk_size,
        )
        media_type = "application/json; charset=utf-8"

    def counted_stream() -> Any:
        yield from stream
        metrics.EXPORT_ROWS.labels(format=export_format).inc(count)
        logger.info(
            "usage export streamed",
            extra={"format": export_format, "rows": count, "tenant_id": filters.tenant_id},
        )

    return StreamingResponse(counted_stream(), media_type=media_type, headers=headers)


# ---------------------------------------------------------------------------
# API-key administration
# ---------------------------------------------------------------------------


@router.get("/v1/keys", tags=["administration"])
def list_keys(
    principal: AdminPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    tenant_id: str | None = Query(default=None),
    limit: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    page_limit, page_offset = _page(settings, limit, offset)
    stmt = select(ApiKey)
    if tenant_id is not None:
        if not TENANT_ID_RE.fullmatch(tenant_id):
            raise _invalid("invalid_tenant_id", "tenant_id must match tenant_<lowercase slug>")
        stmt = stmt.where(ApiKey.tenant_id == tenant_id)
    stmt = stmt.order_by(ApiKey.created_at.desc(), ApiKey.key_id).limit(page_limit + 1).offset(page_offset)
    keys = list(session.scalars(stmt).all())
    has_more = len(keys) > page_limit
    return {
        "data": [api_key_to_dict(record) for record in keys[:page_limit]],
        "meta": {
            "limit": page_limit,
            "offset": page_offset,
            "has_more": has_more,
            "tenant_id": tenant_id,
        },
    }


@router.post("/v1/keys", tags=["administration"], status_code=201)
def create_key(
    payload: Annotated[KeyCreateIn, Body(...)],
    principal: AdminPrincipal,
    session: SessionDep,
    settings: SettingsDep,
) -> JSONResponse:
    try:
        created = create_api_key(
            session,
            tenant_id=payload.tenant_id,
            scope=payload.scope,
            settings=settings.auth,
            expires_at=payload.expires_at,
            label=payload.label,
            actor_key_id=principal.key_id,
        )
    except ValueError as exc:
        raise _invalid("invalid_key_request", str(exc)) from exc
    session.commit()
    logger.info(
        "api key created",
        extra={"key_id": created.record.key_id, "tenant_id": created.record.tenant_id},
    )
    return JSONResponse(
        status_code=201,
        content={
            "api_key": created.plaintext,
            "key": api_key_to_dict(created.record),
            "warning": KEY_SHOWN_ONCE_WARNING,
        },
    )


@router.delete("/v1/keys/{key_id}", tags=["administration"])
def delete_key(
    key_id: str,
    principal: AdminPrincipal,
    session: SessionDep,
) -> dict[str, Any]:
    try:
        record, revoked_now = revoke_api_key(
            session, key_id=key_id, actor_key_id=principal.key_id
        )
    except LookupError as exc:
        raise APIError(404, "key_not_found", "API key not found.", error_type="not_found_error") from exc
    session.commit()
    logger.info(
        "api key revocation requested",
        extra={"key_id": record.key_id, "tenant_id": record.tenant_id},
    )
    return {"key": api_key_to_dict(record), "revoked_now": revoked_now}


# ---------------------------------------------------------------------------
# Retention administration
# ---------------------------------------------------------------------------


@router.post("/v1/admin/retention/run", tags=["administration"])
def run_retention_route(
    principal: AdminPrincipal,
    session: SessionDep,
    settings: SettingsDep,
    payload: Annotated[RetentionRequest | None, Body()] = None,
) -> dict[str, Any]:
    days = payload.days if payload and payload.days is not None else settings.retention.days
    batch_size = (
        payload.batch_size
        if payload and payload.batch_size is not None
        else settings.retention.batch_size
    )
    dry_run = payload.dry_run if payload else False
    cutoff = retention_cutoff(days)
    result = run_retention(
        session,
        cutoff=cutoff,
        batch_size=batch_size,
        dry_run=dry_run,
        days=days,
    )
    add_audit_event(
        session,
        action="retention.ran",
        tenant_id=None,
        actor_key_id=principal.key_id,
        detail=result.to_dict(),
    )
    session.commit()
    logger.info(
        "retention run completed",
        extra={"count": result.deleted if not dry_run else result.would_delete, "reason": "retention"},
    )
    payload_out = result.to_dict()
    payload_out["note"] = (
        "Only usage events are deleted. API-key and audit records are retained. "
        "Confirm backup, accounting, and legal obligations before production use."
    )
    return payload_out