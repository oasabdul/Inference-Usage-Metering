"""Offline SQLite demonstration.

The demo uses synthetic token counts to exercise the API contract. They are
illustrative values, not measurements from a model or GPU.
"""

from __future__ import annotations

import json
import secrets
import sys
import tempfile
import warnings
from datetime import timedelta
from pathlib import Path
from typing import Any, TextIO

warnings.filterwarnings(
    "ignore", message=r"Using `httpx` with `starlette\.testclient`.*"
)

from fastapi.testclient import TestClient  # noqa: E402

from .app import create_app  # noqa: E402
from .config import (
    AggregationSettings,
    AppConfig,
    AuthSettings,
    DatabaseSettings,
    IngestionSettings,
    LoggingSettings,
    RateLimitSettings,
    ServerSettings,
)
from .db import create_db_engine, create_session_factory, head_revision, run_migrations
from .security import create_api_key
from .timeutils import format_datetime, utcnow

SYNTHETIC_NOTICE = (
    "Synthetic demo events. Token values are illustrative API fixtures, not measurements. "
    "No prompts or completions are sent or stored."
)


def _say(stream: TextIO, message: str = "") -> None:
    print(message, file=stream, flush=True)


def _event_id(index: int) -> str:
    return f"evt_{index:032x}"


def _event(
    index: int,
    *,
    tenant_id: str,
    model: str,
    status: str,
    usage_status: str,
    tokens: tuple[int | None, int | None, int | None],
    started_at: Any,
    duration_ms: int,
) -> dict[str, Any]:
    input_tokens, output_tokens, total_tokens = tokens
    completed_at = started_at + timedelta(milliseconds=duration_ms)
    return {
        "event_id": _event_id(index),
        "request_id": f"req_{index:032x}",
        "tenant_id": tenant_id,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "started_at": format_datetime(started_at),
        "completed_at": format_datetime(completed_at),
        "duration_ms": duration_ms,
        "status": status,
        "runtime": "vllm",
        "gpu_node": "gpu-01",
        "usage_status": usage_status,
        "metadata": {"demo": "synthetic", "route": "chat-completions"},
    }


def run_demo(output_dir: str | Path | None = None, *, stream: TextIO | None = None) -> dict[str, Any]:
    out = stream or sys.stdout
    if output_dir is None:
        workspace = Path(tempfile.mkdtemp(prefix="usage-metering-demo-"))
    else:
        workspace = Path(output_dir).expanduser().resolve()
        workspace.mkdir(parents=True, exist_ok=True)

    run_id = utcnow().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2)
    database_path = workspace / f"metering-demo-{run_id}.db"
    json_path = workspace / f"usage-export-{run_id}.json"
    csv_path = workspace / f"usage-export-{run_id}.csv"
    database_url = f"sqlite:///{database_path}"

    settings = AppConfig(
        service_name="inference-usage-metering-demo",
        environment="demo",
        database=DatabaseSettings(url=database_url),
        server=ServerSettings(host="127.0.0.1", port=8081, docs_enabled=False),
        ingestion=IngestionSettings(),
        auth=AuthSettings(),
        aggregation=AggregationSettings(),
        rate_limit=RateLimitSettings(enabled=False),
        logging=LoggingSettings(level="warning", format="text"),
    )

    _say(out, "Inference Usage Metering demo")
    _say(out, "=============================")
    _say(out, SYNTHETIC_NOTICE)
    _say(out)
    _say(out, f"Workspace: {workspace}")
    _say(out, f"Database: {database_url}")

    run_migrations(database_url)
    _say(out, f"Migrations: head {head_revision()}")

    engine = create_db_engine(settings.database)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            admin = create_api_key(
                session,
                tenant_id="tenant_platform",
                scope="admin",
                settings=settings.auth,
                label="demo-admin",
            )
            acme_ingest = create_api_key(
                session,
                tenant_id="tenant_acme",
                scope="ingest",
                settings=settings.auth,
                label="demo-acme-ingest",
            )
            acme_read = create_api_key(
                session,
                tenant_id="tenant_acme",
                scope="read",
                settings=settings.auth,
                label="demo-acme-read",
            )
            globex_ingest = create_api_key(
                session,
                tenant_id="tenant_globex",
                scope="ingest",
                settings=settings.auth,
                label="demo-globex-ingest",
            )
            session.commit()
            keys = {
                "admin": admin.plaintext,
                "acme_ingest": acme_ingest.plaintext,
                "acme_read": acme_read.plaintext,
                "globex_ingest": globex_ingest.plaintext,
                "admin_id": admin.record.key_id,
                "acme_ingest_id": acme_ingest.record.key_id,
                "acme_read_id": acme_read.record.key_id,
                "globex_ingest_id": globex_ingest.record.key_id,
            }
    finally:
        engine.dispose()

    _say(out, "Tenants: tenant_acme, tenant_globex, tenant_platform (admin)")
    _say(out, f"API key IDs: {keys['acme_ingest_id']}, {keys['globex_ingest_id']}")
    _say(out, "Full demo keys are ephemeral and are not printed.")
    _say(out)

    now = utcnow().replace(microsecond=0)
    day_zero = now - timedelta(hours=3)
    day_one = now - timedelta(days=1, hours=3)
    day_two = now - timedelta(days=2, hours=3)

    acme_events = [
        _event(
            1,
            tenant_id="tenant_acme",
            model="chat",
            status="success",
            usage_status="available",
            tokens=(120, 80, 200),
            started_at=day_two,
            duration_ms=2000,
        ),
        _event(
            2,
            tenant_id="tenant_acme",
            model="chat",
            status="success",
            usage_status="available",
            tokens=(200, 150, 350),
            started_at=day_one,
            duration_ms=1500,
        ),
        _event(
            3,
            tenant_id="tenant_acme",
            model="summarize",
            status="success",
            usage_status="available",
            tokens=(500, 220, 720),
            started_at=day_zero,
            duration_ms=3200,
        ),
        _event(
            4,
            tenant_id="tenant_acme",
            model="chat",
            status="failed",
            usage_status="available",
            tokens=(70, 10, 80),
            started_at=day_one.replace(minute=10),
            duration_ms=900,
        ),
        _event(
            5,
            tenant_id="tenant_acme",
            model="summarize",
            status="cancelled",
            usage_status="unavailable",
            tokens=(None, None, None),
            started_at=day_one.replace(minute=20),
            duration_ms=300,
        ),
        _event(
            6,
            tenant_id="tenant_acme",
            model="chat",
            status="partial",
            usage_status="partial",
            tokens=(50, None, None),
            started_at=day_zero.replace(minute=10),
            duration_ms=1200,
        ),
        _event(
            7,
            tenant_id="tenant_acme",
            model="chat",
            status="success",
            usage_status="available",
            tokens=(90, 45, 135),
            started_at=day_zero.replace(minute=20),
            duration_ms=1100,
        ),
    ]
    globex_events = [
        _event(
            8,
            tenant_id="tenant_globex",
            model="chat",
            status="success",
            usage_status="available",
            tokens=(60, 40, 100),
            started_at=day_one.replace(minute=30),
            duration_ms=700,
        ),
        _event(
            9,
            tenant_id="tenant_globex",
            model="embed",
            status="success",
            usage_status="available",
            tokens=(300, 0, 300),
            started_at=day_zero.replace(minute=30),
            duration_ms=250,
        ),
    ]

    app = create_app(settings)
    headers_admin = {"Authorization": f"Bearer {keys['admin']}"}
    headers_acme = {"Authorization": f"Bearer {keys['acme_read']}"}
    window = {
        "start": format_datetime(now - timedelta(days=7)),
        "end": format_datetime(now + timedelta(minutes=1)),
    }

    def expect(response: Any, statuses: set[int]) -> Any:
        if response.status_code not in statuses:
            raise RuntimeError(
                f"unexpected demo response {response.status_code}: {response.text[:400]}"
            )
        return response

    with TestClient(app) as client:
        for payload in acme_events:
            result = expect(
                client.post(
                    "/v1/events",
                    json=payload,
                    headers={"Authorization": f"Bearer {keys['acme_ingest']}"},
                ),
                {201},
            ).json()
            if result.get("duplicate"):
                raise RuntimeError("fresh demo event was unexpectedly a duplicate")

        batch = expect(
            client.post(
                "/v1/events/batch",
                json={"events": globex_events, "atomic": True},
                headers={"Authorization": f"Bearer {keys['globex_ingest']}"},
            ),
            {201},
        ).json()
        if batch["summary"]["created"] != len(globex_events):
            raise RuntimeError("demo batch did not create all globex events")

        duplicate = expect(
            client.post(
                "/v1/events",
                json=acme_events[0],
                headers={"Authorization": f"Bearer {keys['acme_ingest']}"},
            ),
            {200},
        ).json()
        if not duplicate.get("duplicate"):
            raise RuntimeError("demo duplicate was not reported as a duplicate")

        totals_response = expect(
            client.get("/v1/usage", params=window, headers=headers_admin), {200}
        ).json()
        total_rows = totals_response["totals"]
        expected_requests = len(acme_events) + len(globex_events)
        if total_rows["requests"] != expected_requests:
            raise RuntimeError(
                f"duplicate accounting mismatch: {total_rows['requests']} != {expected_requests}"
            )

        daily = expect(
            client.get("/v1/usage/daily", params=window, headers=headers_admin), {200}
        ).json()["data"]
        models = expect(
            client.get("/v1/usage/models", params=window, headers=headers_admin), {200}
        ).json()["data"]
        customers = expect(
            client.get("/v1/usage/customers", params=window, headers=headers_admin), {200}
        ).json()["data"]
        acme_totals = expect(
            client.get("/v1/usage", params=window, headers=headers_acme), {200}
        ).json()["totals"]

        export_params = {**window, "format": "json"}
        json_response = expect(
            client.get("/v1/usage/export", params=export_params, headers=headers_admin), {200}
        )
        json_path.write_text(json_response.text, encoding="utf-8")
        json_envelope = json.loads(json_response.text)
        if json_envelope["meta"]["count"] != expected_requests:
            raise RuntimeError("JSON export row count mismatch")

        csv_response = expect(
            client.get(
                "/v1/usage/export",
                params={**window, "format": "csv"},
                headers=headers_admin,
            ),
            {200},
        )
        csv_path.write_text(csv_response.text, encoding="utf-8")
        csv_lines = len([line for line in csv_response.text.splitlines() if line])
        if csv_lines - 1 != expected_requests:
            raise RuntimeError("CSV export row count mismatch")

        metrics_response = expect(client.get("/metrics"), {200})
        if b"pai_metering_events_total" not in metrics_response.content:
            raise RuntimeError("metrics endpoint is missing ingestion metrics")

    _say(out, f"Ingested {expected_requests} unique events (including failed, cancelled, partial).")
    _say(out, "One duplicate POST returned duplicate=true and was not double-counted.")
    _say(out)
    _say(out, "Usage totals (synthetic, all tenants):")
    _say(
        out,
        "  requests={requests} successful={successful} failed={failed} "
        "cancelled={cancelled} partial={partial}".format(**total_rows),
    )
    _say(
        out,
        "  successful input_tokens={input_tokens} output_tokens={output_tokens} "
        "total_tokens={total_tokens} usage_coverage={usage_coverage}".format(**total_rows),
    )
    _say(out, "  Token totals exclude failed/cancelled/partial events by design.")
    _say(out)
    _say(out, "Daily usage:")
    for row in daily:
        _say(
            out,
            "  {date}: requests={requests} successful={successful} total_tokens={total_tokens}".format(
                **row
            ),
        )
    _say(out)
    _say(out, "Model usage:")
    for row in models:
        _say(
            out,
            "  {model}: requests={requests} successful={successful} total_tokens={total_tokens}".format(
                **row
            ),
        )
    _say(out)
    _say(out, "Customer usage (admin view):")
    for row in customers:
        _say(
            out,
            "  {tenant_id}: requests={requests} successful={successful}".format(**row),
        )
    _say(out)
    _say(
        out,
        "Acme read-key totals: requests={requests} total_tokens={total_tokens}".format(
            **acme_totals
        ),
    )
    _say(out)
    _say(out, f"JSON export: {json_path} ({json_envelope['meta']['count']} rows)")
    _say(out, f"CSV export: {csv_path} ({csv_lines - 1} rows)")
    _say(out, "Prometheus metrics endpoint responded with pai_metering_* metrics.")
    _say(out)
    _say(out, "Demo completed successfully. No PostgreSQL, Redis, Docker, or GPU was used.")

    return {
        "workspace": str(workspace),
        "database": str(database_path),
        "json_export": str(json_path),
        "csv_export": str(csv_path),
        "totals": total_rows,
        "daily": daily,
        "models": models,
        "customers": customers,
        "events": expected_requests,
    }