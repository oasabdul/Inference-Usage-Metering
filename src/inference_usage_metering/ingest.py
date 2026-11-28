"""Event preparation and idempotent insertion."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import Table, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from . import metrics
from .auth import Principal
from .config import AppConfig
from .errors import APIError
from .models import ApiKey, UsageEvent
from .schemas import (
    EventIn,
    EventValidationFailure,
    ValidatedEvent,
    validate_event_payload,
)
from .timeutils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedEvent:
    event: EventIn
    warnings: list[dict[str, str]]
    record: UsageEvent


@dataclass(frozen=True)
class IngestResult:
    event_id: str
    duplicate: bool
    tenant_id: str
    warnings: list[dict[str, str]]
    status_code: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "duplicate": self.duplicate,
            "tenant_id": self.tenant_id,
            "warnings": self.warnings,
        }


@dataclass
class BatchIngestResult:
    results: list[dict[str, Any]] = field(default_factory=list)
    created: int = 0
    duplicate: int = 0
    errors: int = 0
    status_code: int = 201

    @property
    def summary(self) -> dict[str, int]:
        return {
            "received": len(self.results),
            "created": self.created,
            "duplicate": self.duplicate,
            "errors": self.errors,
        }

    def to_dict(self) -> dict[str, Any]:
        return {"results": self.results, "summary": self.summary}


def _log_validation_warnings(prepared: PreparedEvent) -> None:
    for warning in prepared.warnings:
        logger.warning(
            "usage event accepted with warning",
            extra={
                "event_id": prepared.record.event_id,
                "tenant_id": prepared.record.tenant_id,
                "model": prepared.record.model,
                "reason": warning.get("code"),
            },
        )


def _resolve_tenant(event: EventIn, principal: Principal) -> str:
    if event.tenant_id is not None:
        if principal.scope != "admin" and event.tenant_id != principal.tenant_id:
            raise APIError(
                403,
                "tenant_mismatch",
                "An ingest key can only write events for its own tenant.",
                error_type="permission_error",
            )
        return event.tenant_id
    return principal.tenant_id


def _resolve_api_key_id(
    event: EventIn,
    principal: Principal,
    tenant_id: str,
    session: Session,
) -> str:
    if event.api_key_id is not None:
        key_record = session.get(ApiKey, event.api_key_id)
        if key_record is None:
            raise APIError(
                422,
                "api_key_not_found",
                "event api_key_id does not identify a known API key.",
            )
        if key_record.tenant_id != tenant_id:
            raise APIError(
                422,
                "api_key_tenant_mismatch",
                "event api_key_id belongs to a different tenant.",
            )
        return event.api_key_id

    # ``api_key_id`` is resolved from the authenticated principal when the event
    # does not supply one. This includes an admin key ingesting for another tenant;
    # the admin key is then the service-attribution key for that event.
    return principal.key_id


def prepare_event(
    raw: Any,
    *,
    principal: Principal,
    settings: AppConfig,
    session: Session,
) -> PreparedEvent:
    validated: ValidatedEvent = validate_event_payload(raw, settings.ingestion)
    event = validated.event
    tenant_id = _resolve_tenant(event, principal)
    api_key_id = _resolve_api_key_id(event, principal, tenant_id, session)
    record = UsageEvent(
        event_id=event.event_id,
        request_id=event.request_id,
        tenant_id=tenant_id,
        api_key_id=api_key_id,
        model=event.model,
        input_tokens=event.input_tokens,
        output_tokens=event.output_tokens,
        total_tokens=event.total_tokens,
        started_at=event.started_at,
        completed_at=event.completed_at,
        duration_ms=event.duration_ms,
        status=event.status,
        runtime=event.runtime,
        gpu_node=event.gpu_node,
        usage_status=event.usage_status,
        event_metadata=event.metadata,
        received_at=utcnow(),
    )
    return PreparedEvent(event=event, warnings=validated.warnings, record=record)


def _insert_ignore(session: Session, record: UsageEvent) -> int:
    table = cast(Table, UsageEvent.__table__)
    values = {
        "event_id": record.event_id,
        "request_id": record.request_id,
        "tenant_id": record.tenant_id,
        "api_key_id": record.api_key_id,
        "model": record.model,
        "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "total_tokens": record.total_tokens,
        "started_at": record.started_at,
        "completed_at": record.completed_at,
        "duration_ms": record.duration_ms,
        "status": record.status,
        "runtime": record.runtime,
        "gpu_node": record.gpu_node,
        "usage_status": record.usage_status,
        "metadata": record.event_metadata,
        "received_at": record.received_at,
    }
    statement: Any
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        statement = sqlite_insert(table).values(**values).on_conflict_do_nothing(
            index_elements=["event_id"]
        )
    elif dialect == "postgresql":
        statement = (
            postgres_insert(table)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["event_id"])
            .returning(table.c.event_id)
        )
        # psycopg does not expose a reliable rowcount for DO NOTHING. RETURNING
        # yields the inserted row only when the conflict clause did not fire.
        return 1 if session.execute(statement).first() is not None else 0
    else:
        raise RuntimeError(f"unsupported database dialect: {dialect}")
    result = session.execute(statement)
    return int(cast(CursorResult[Any], result).rowcount or 0)


def _existing_tenant(session: Session, event_id: str) -> str | None:
    return session.scalar(select(UsageEvent.tenant_id).where(UsageEvent.event_id == event_id))


def _duplicate_conflict(
    session: Session,
    *,
    event_id: str,
    tenant_id: str,
    status_code: int = 409,
) -> APIError | None:
    existing = _existing_tenant(session, event_id)
    if existing is not None and existing != tenant_id:
        return APIError(
            status_code,
            "event_id_conflict",
            "This event_id already exists for a different tenant.",
            error_type="conflict_error",
        )
    return None


def ingest_event(
    session: Session,
    raw: Any,
    *,
    principal: Principal,
    settings: AppConfig,
) -> IngestResult:
    try:
        prepared = prepare_event(raw, principal=principal, settings=settings, session=session)
    except EventValidationFailure as exc:
        metrics.EVENTS.labels(result="invalid").inc()
        raise APIError(
            422,
            exc.code,
            exc.message,
            details=exc.details,
        ) from exc
    _log_validation_warnings(prepared)
    inserted = _insert_ignore(session, prepared.record)
    event_id = prepared.record.event_id
    tenant_id = prepared.record.tenant_id

    if inserted:
        session.commit()
        metrics.EVENTS.labels(result="created").inc()
        logger.info(
            "usage event stored",
            extra={
                "event_id": event_id,
                "tenant_id": tenant_id,
                "model": prepared.record.model,
            },
        )
        return IngestResult(
            event_id=event_id,
            duplicate=False,
            tenant_id=tenant_id,
            warnings=prepared.warnings,
            status_code=201,
        )

    conflict = _duplicate_conflict(session, event_id=event_id, tenant_id=tenant_id)
    if conflict is not None:
        session.rollback()
        metrics.EVENTS.labels(result="conflict").inc()
        logger.warning(
            "event_id conflict across tenants",
            extra={"event_id": event_id, "tenant_id": tenant_id},
        )
        raise conflict

    session.commit()
    metrics.EVENTS.labels(result="duplicate").inc()
    logger.info(
        "duplicate usage event ignored",
        extra={"event_id": event_id, "tenant_id": tenant_id},
    )
    return IngestResult(
        event_id=event_id,
        duplicate=True,
        tenant_id=tenant_id,
        warnings=prepared.warnings,
        status_code=200,
    )


def _error_result(event_id: str | None, code: str, message: str, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {
        "event_id": event_id,
        "status": "error",
        "duplicate": False,
        "error": error,
    }


def _raw_event_id(raw: Any) -> str | None:
    if isinstance(raw, dict):
        value = raw.get("event_id")
        if isinstance(value, str):
            return value
    return None


def ingest_batch(
    session: Session,
    raw_events: list[Any],
    *,
    principal: Principal,
    settings: AppConfig,
    atomic: bool,
) -> BatchIngestResult:
    outcome = BatchIngestResult()
    prepared_slots: list[PreparedEvent | None] = [None] * len(raw_events)
    errors_raised = False

    for index, raw in enumerate(raw_events):
        event_id = _raw_event_id(raw)
        try:
            prepared_item = prepare_event(
                raw, principal=principal, settings=settings, session=session
            )
            prepared_slots[index] = prepared_item
            _log_validation_warnings(prepared_item)
        except EventValidationFailure as exc:
            errors_raised = True
            outcome.errors += 1
            outcome.results.append(
                _error_result(event_id, exc.code, exc.message, exc.details)
            )
            metrics.BATCH_EVENTS.labels(result="invalid").inc()
        except APIError as exc:
            errors_raised = True
            outcome.errors += 1
            outcome.results.append(_error_result(event_id, exc.code, exc.message, exc.details))
            metrics.BATCH_EVENTS.labels(result="error").inc()

    if atomic and errors_raised:
        session.rollback()
        raise APIError(
            422,
            "atomic_batch_failed",
            "Atomic batch rejected because one or more events failed validation.",
            details=outcome.results,
        )

    ordered: list[dict[str, Any]] = []
    validation_errors = iter(outcome.results)
    for prepared in prepared_slots:
        if prepared is None:
            ordered.append(next(validation_errors))
            continue

        record = prepared.record
        inserted = _insert_ignore(session, record)
        if inserted:
            outcome.created += 1
            metrics.BATCH_EVENTS.labels(result="created").inc()
            ordered.append(
                {
                    "event_id": record.event_id,
                    "status": "created",
                    "duplicate": False,
                    "tenant_id": record.tenant_id,
                    "warnings": prepared.warnings,
                }
            )
            continue

        conflict = _duplicate_conflict(
            session,
            event_id=record.event_id,
            tenant_id=record.tenant_id,
        )
        if conflict is not None:
            if atomic:
                session.rollback()
                raise APIError(
                    422,
                    "atomic_batch_failed",
                    "Atomic batch rejected because an event_id belongs to another tenant.",
                    details=[_error_result(record.event_id, conflict.code, conflict.message)],
                )
            outcome.errors += 1
            metrics.BATCH_EVENTS.labels(result="conflict").inc()
            ordered.append(_error_result(record.event_id, conflict.code, conflict.message))
            continue

        outcome.duplicate += 1
        metrics.BATCH_EVENTS.labels(result="duplicate").inc()
        ordered.append(
            {
                "event_id": record.event_id,
                "status": "duplicate",
                "duplicate": True,
                "tenant_id": record.tenant_id,
                "warnings": prepared.warnings,
            }
        )

    outcome.results = ordered
    session.commit()
    if outcome.results and all(item.get("status") == "duplicate" for item in outcome.results):
        outcome.status_code = 200
    elif outcome.errors:
        outcome.status_code = 207
    elif outcome.created:
        outcome.status_code = 201
    else:
        outcome.status_code = 200

    logger.info(
        "usage event batch processed",
        extra={
            "tenant_id": principal.tenant_id,
            "count": len(raw_events),
            "created": outcome.created,
            "duplicate": outcome.duplicate,
            "errors": outcome.errors,
        },
    )
    return outcome