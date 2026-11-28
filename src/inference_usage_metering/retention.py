"""Bounded retention deletion.

Only usage events are deleted. API-key rows and key audit records are kept so
that key lifecycle history is not silently erased.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from . import metrics
from .models import UsageEvent
from .timeutils import ensure_utc, format_datetime, utcnow


@dataclass(frozen=True)
class RetentionResult:
    cutoff: datetime
    days: int | None
    deleted: int
    would_delete: int
    dry_run: bool
    batches: int

    def to_dict(self) -> dict[str, object]:
        return {
            "cutoff": format_datetime(self.cutoff),
            "days": self.days,
            "deleted": self.deleted,
            "would_delete": self.would_delete,
            "dry_run": self.dry_run,
            "batches": self.batches,
        }


def retention_cutoff(days: int) -> datetime:
    return utcnow() - timedelta(days=days)


def run_retention(
    session: Session,
    *,
    cutoff: datetime,
    batch_size: int = 1000,
    dry_run: bool = False,
    days: int | None = None,
) -> RetentionResult:
    cutoff = ensure_utc(cutoff, field="cutoff")
    old_condition = UsageEvent.started_at < cutoff

    if dry_run:
        would_delete = int(session.scalar(select(func.count()).select_from(UsageEvent).where(old_condition)) or 0)
        metrics.RETENTION_RUNS.labels(mode="dry_run").inc()
        return RetentionResult(
            cutoff=cutoff,
            days=days,
            deleted=0,
            would_delete=would_delete,
            dry_run=True,
            batches=0,
        )

    deleted = 0
    batches = 0
    while True:
        ids = list(
            session.scalars(
                select(UsageEvent.event_id)
                .where(old_condition)
                .order_by(UsageEvent.started_at, UsageEvent.event_id)
                .limit(batch_size)
            ).all()
        )
        if not ids:
            break
        result = session.execute(delete(UsageEvent).where(UsageEvent.event_id.in_(ids)))
        session.commit()
        removed = int(cast(CursorResult[Any], result).rowcount or 0)
        deleted += removed
        batches += 1
        if removed == 0:
            break

    metrics.RETENTION_DELETED.inc(deleted)
    metrics.RETENTION_RUNS.labels(mode="delete").inc()
    return RetentionResult(
        cutoff=cutoff,
        days=days,
        deleted=deleted,
        would_delete=0,
        dry_run=False,
        batches=batches,
    )