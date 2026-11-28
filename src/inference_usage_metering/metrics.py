"""Prometheus metrics.

Labels are deliberately bounded. Tenant IDs, event IDs, API keys, request IDs,
and user input never appear as metric labels.
"""

from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

HTTP_REQUESTS = Counter(
    "pai_metering_http_requests_total",
    "HTTP requests handled, by method, route template, and status.",
    ["method", "path", "status"],
)
HTTP_DURATION = Histogram(
    "pai_metering_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HTTP_IN_FLIGHT = Gauge(
    "pai_metering_http_requests_in_flight",
    "HTTP requests currently being processed.",
)
EVENTS = Counter(
    "pai_metering_events_total",
    "Usage event ingestion outcomes.",
    ["result"],
)
BATCH_EVENTS = Counter(
    "pai_metering_batch_events_total",
    "Per-event outcomes inside batch ingestion.",
    ["result"],
)
AUTH_FAILURES = Counter(
    "pai_metering_auth_failures_total",
    "Authentication failures by reason.",
    ["reason"],
)
RATE_LIMIT_REJECTIONS = Counter(
    "pai_metering_rate_limit_rejections_total",
    "Requests rejected by the rate limiter.",
    ["kind"],
)
EXPORTS = Counter(
    "pai_metering_exports_total",
    "Export requests by format.",
    ["format"],
)
EXPORT_ROWS = Counter(
    "pai_metering_export_rows_total",
    "Rows streamed in exports by format.",
    ["format"],
)
RETENTION_DELETED = Counter(
    "pai_metering_retention_deleted_events_total",
    "Usage events deleted by retention runs.",
)
RETENTION_RUNS = Counter(
    "pai_metering_retention_runs_total",
    "Retention runs by mode.",
    ["mode"],
)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST