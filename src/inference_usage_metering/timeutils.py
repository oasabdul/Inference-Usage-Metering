"""UTC timestamp parsing and formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime, *, field: str = "timestamp") -> datetime:
    """Normalise a datetime to aware UTC or raise ``ValueError``."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must include a UTC offset")
    return value.astimezone(UTC)


def format_datetime(value: datetime) -> str:
    """Format as RFC 3339 in UTC with a ``Z`` suffix.

    SQLite returns naive datetimes even for timezone-aware columns; those values
    are stored as UTC by :class:`inference_usage_metering.models.UTCDateTime`.
    """

    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    else:
        value = value.astimezone(UTC)
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_cli_datetime(value: str, *, end_of_day: bool = False) -> datetime:
    """Parse a date or RFC 3339 timestamp for CLI arguments."""

    text = value.strip()
    if len(text) == 10:
        parsed = datetime.fromisoformat(text)
        if end_of_day:
            parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a UTC offset")
    return parsed.astimezone(UTC)