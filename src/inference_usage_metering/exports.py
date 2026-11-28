"""Streaming JSON and CSV exports."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from .aggregations import QueryFilters, apply_filters
from .config import AppConfig
from .db import create_db_engine
from .models import UsageEvent
from .serialization import EXPORT_COLUMNS, event_to_export_row
from .timeutils import format_datetime, utcnow

ExportFormat = Literal["csv", "json"]


class ExportLimitExceeded(RuntimeError):
    def __init__(self, count: int, maximum: int) -> None:
        super().__init__(
            f"export would contain {count} rows, above the configured maximum of {maximum}; "
            "narrow the time range or filters"
        )
        self.count = count
        self.maximum = maximum


def count_export_rows(session: Session, filters: QueryFilters) -> int:
    stmt = apply_filters(select(func.count()).select_from(UsageEvent), filters)
    return int(session.scalar(stmt) or 0)


def _event_query(filters: QueryFilters) -> Any:
    stmt = select(UsageEvent)
    stmt = apply_filters(stmt, filters)
    return stmt.order_by(UsageEvent.started_at, UsageEvent.event_id)


def json_export_meta(filters: QueryFilters, count: int) -> dict[str, Any]:
    return {
        "format": "json",
        "count": count,
        "generated_at": format_datetime(utcnow()),
        "start": format_datetime(filters.start),
        "end": format_datetime(filters.end),
        "tenant_id": filters.tenant_id,
        "model": filters.model,
        "api_key_id": filters.api_key_id,
        "status": filters.status,
        "metadata_included": False,
        "token_fields": "null means the value is unknown and was not estimated",
    }


def csv_chunks(
    session_factory: sessionmaker[Session],
    filters: QueryFilters,
    *,
    chunk_size: int = 500,
) -> Iterator[str]:
    """Yield a stable-header CSV without loading the full result set."""

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(EXPORT_COLUMNS)
    yield buffer.getvalue()
    buffer.seek(0)
    buffer.truncate(0)

    with session_factory() as session:
        result = session.execute(_event_query(filters).execution_options(yield_per=chunk_size))
        counter = 0
        for event in result.scalars():
            row = event_to_export_row(event)
            writer.writerow(["" if row[column] is None else row[column] for column in EXPORT_COLUMNS])
            counter += 1
            if counter % chunk_size == 0:
                yield buffer.getvalue()
                buffer.seek(0)
                buffer.truncate(0)
        if buffer.tell():
            yield buffer.getvalue()


def json_chunks(
    session_factory: sessionmaker[Session],
    filters: QueryFilters,
    *,
    count: int,
    chunk_size: int = 500,
) -> Iterator[str]:
    yield '{"data":['
    with session_factory() as session:
        result = session.execute(_event_query(filters).execution_options(yield_per=chunk_size))
        first = True
        for event in result.scalars():
            separator = "" if first else ","
            first = False
            payload = json.dumps(event_to_export_row(event), separators=(",", ":"), ensure_ascii=False)
            yield separator + payload
    yield '],"meta":'
    yield json.dumps(json_export_meta(filters, count), separators=(",", ":"), ensure_ascii=False)
    yield "}\n"


def export_to_path(
    settings: AppConfig,
    filters: QueryFilters,
    *,
    export_format: ExportFormat,
    output: Path,
) -> int:
    """Write an export to a file (or an already-open text sink)."""

    engine = create_db_engine(settings.database)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with session_factory() as session:
            count = count_export_rows(session, filters)
        if count > settings.aggregation.max_export_rows:
            raise ExportLimitExceeded(count, settings.aggregation.max_export_rows)

        chunks: Iterator[str]
        if export_format == "csv":
            chunks = csv_chunks(
                session_factory, filters, chunk_size=settings.aggregation.export_chunk_size
            )
        else:
            chunks = json_chunks(
                session_factory,
                filters,
                count=count,
                chunk_size=settings.aggregation.export_chunk_size,
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", encoding="utf-8", newline="") as handle:
            for chunk in chunks:
                handle.write(chunk)
        return count
    finally:
        engine.dispose()


def export_filename(export_format: ExportFormat, at: datetime | None = None) -> str:
    stamp = (at or utcnow()).strftime("%Y%m%dT%H%M%SZ")
    return f"usage-export-{stamp}.{export_format}"