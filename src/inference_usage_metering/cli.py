"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from . import __version__
from .aggregations import QueryFilters
from .config import (
    ConfigError,
    LoadedConfig,
    load_config,
    public_database_url,
    redact_text,
)
from .db import (
    create_db_engine,
    create_session_factory,
    run_migrations,
    verify_schema,
)
from .errors import APIError
from .exports import ExportLimitExceeded, export_to_path
from .ids import TENANT_ID_RE
from .logging_setup import configure_logging
from .retention import retention_cutoff, run_retention
from .security import add_audit_event, create_api_key
from .timeutils import format_datetime, parse_cli_datetime, utcnow

logger = logging.getLogger(__name__)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="usage-metering",
        description="Idempotent, multi-tenant inference usage metering.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="Run the HTTP API with graceful shutdown.")
    serve.add_argument("--config", type=Path, help="YAML configuration path.")
    serve.add_argument("--host", help="Listen host (overrides configuration and environment).")
    serve.add_argument("--port", type=int, help="Listen port.")

    migrate = subparsers.add_parser("migrate", help="Apply packaged Alembic migrations.")
    migrate.add_argument("--config", type=Path, help="YAML configuration path.")

    validate = subparsers.add_parser("validate", help="Validate configuration without connecting.")
    validate.add_argument("--config", type=Path, help="YAML configuration path.")
    validate.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    create_key = subparsers.add_parser("create-key", help="Create an API key (shown once).")
    create_key.add_argument("--tenant", required=True, help="Tenant ID, e.g. tenant_acme.")
    create_key.add_argument("--scope", required=True, choices=["ingest", "read", "admin"])
    create_key.add_argument("--expires-at", help="RFC 3339 timestamp or YYYY-MM-DD.")
    create_key.add_argument("--label", help="Optional non-secret label.")
    create_key.add_argument("--config", type=Path, help="YAML configuration path.")

    export = subparsers.add_parser("export", help="Export usage events directly from the database.")
    export.add_argument("--config", type=Path, help="YAML configuration path.")
    export.add_argument("--format", required=True, choices=["csv", "json"])
    export.add_argument("--output", required=True, type=Path, help="Output file path.")
    export.add_argument("--tenant", help="Optional tenant filter.")
    export.add_argument("--start", help="RFC 3339 timestamp or YYYY-MM-DD (inclusive).")
    export.add_argument("--end", help="RFC 3339 timestamp or YYYY-MM-DD (exclusive).")
    export.add_argument("--model", help="Optional exact model filter.")
    export.add_argument("--status", choices=["success", "failed", "cancelled", "partial"])

    retention = subparsers.add_parser("retention", help="Delete old usage events in batches.")
    retention.add_argument("--config", type=Path, help="YAML configuration path.")
    retention.add_argument("--days", type=int, help="Retention window; defaults to configuration.")
    retention.add_argument("--batch-size", type=int, help="Deletion batch size.")
    retention.add_argument("--dry-run", action="store_true", help="Count without deleting.")

    demo = subparsers.add_parser("demo", help="Run the offline SQLite demonstration.")
    demo.add_argument("--output", type=Path, help="Directory for demo files.")

    subparsers.add_parser("version", help="Print the version.")
    return parser


def _load(args: argparse.Namespace) -> LoadedConfig | None:
    try:
        return load_config(getattr(args, "config", None))
    except ConfigError as exc:
        print(f"configuration error: {redact_text(str(exc))}", file=sys.stderr)
        for detail in exc.details:
            print(
                f"  {detail.get('loc', '$')}: {redact_text(str(detail.get('msg', '')))}",
                file=sys.stderr,
            )
        return None


def _configure(loaded: LoadedConfig, *, stream: IO[str] | None = None) -> None:
    configure_logging(
        level=loaded.settings.logging.level,
        log_format=loaded.settings.logging.format,
        service_name=loaded.settings.service_name,
        version=__version__,
        stream=stream,
    )


def _migration_failure(exc: Exception) -> int:
    print(
        "database startup check failed. Run 'usage-metering migrate --config CONFIG' "
        f"and verify DATABASE_URL ({type(exc).__name__}).",
        file=sys.stderr,
    )
    return 2


def _cmd_serve(args: argparse.Namespace) -> int:
    try:
        loaded = load_config(
            args.config,
            host_override=args.host,
            port_override=args.port,
        )
    except ConfigError as exc:
        print(f"configuration error: {redact_text(str(exc))}", file=sys.stderr)
        for detail in exc.details:
            print(
                f"  {detail.get('loc', '$')}: {redact_text(str(detail.get('msg', '')))}",
                file=sys.stderr,
            )
        return 2
    _configure(loaded)
    settings = loaded.settings

    try:
        preflight_engine = create_db_engine(settings.database)
        try:
            verify_schema(preflight_engine)
        finally:
            preflight_engine.dispose()
    except Exception as exc:
        logger.error(
            "preflight schema check failed",
            extra={"error_type": type(exc).__name__},
        )
        return _migration_failure(exc)

    from .app import create_app

    app = create_app(settings)
    try:
        import uvicorn

        uvicorn.run(
            app,
            host=settings.server.host,
            port=settings.server.port,
            log_config=None,
            log_level=settings.logging.level,
            access_log=False,
            timeout_keep_alive=settings.server.keep_alive_seconds,
            timeout_graceful_shutdown=settings.server.shutdown_timeout_seconds,
            lifespan="on",
        )
    except KeyboardInterrupt:
        logger.info("shutdown requested")
        return 0
    except Exception as exc:
        logger.error("server failed", extra={"error_type": type(exc).__name__})
        return 1
    return 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    loaded = _load(args)
    if loaded is None:
        return 2
    _configure(loaded, stream=sys.stderr)
    settings = loaded.settings
    try:
        run_migrations(settings.database.url)
    except Exception as exc:
        logger.error("migration failed", extra={"error_type": type(exc).__name__})
        print(
            f"migration failed ({type(exc).__name__}). Check DATABASE_URL, database "
            "permissions, and connectivity.",
            file=sys.stderr,
        )
        return 1
    print(f"Migrated {public_database_url(settings.database.url)} to head revision.")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        loaded = load_config(args.config)
    except ConfigError as exc:
        if args.json:
            payload = {
                "valid": False,
                "errors": exc.details
                or [{"loc": "$", "msg": redact_text(str(exc)), "type": "config_error"}],
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"configuration error: {redact_text(str(exc))}", file=sys.stderr)
            for detail in exc.details:
                print(
                    f"  {detail.get('loc', '$')}: {redact_text(str(detail.get('msg', '')))}",
                    file=sys.stderr,
                )
        return 1

    if args.json:
        payload = loaded.redacted()
        payload["valid"] = True
        payload["source"] = str(loaded.source_path) if loaded.source_path else None
        print(json.dumps(payload, indent=2, default=str))
    else:
        print("Configuration is valid.")
        print(f"Source: {loaded.source_path or 'built-in defaults'}")
        print(f"Database: {public_database_url(loaded.settings.database.url)}")
        print(f"Listen: {loaded.settings.server.host}:{loaded.settings.server.port}")
    return 0


def _cmd_create_key(args: argparse.Namespace) -> int:
    loaded = _load(args)
    if loaded is None:
        return 2
    _configure(loaded, stream=sys.stderr)
    settings = loaded.settings

    expires_at: datetime | None = None
    if args.expires_at:
        try:
            expires_at = parse_cli_datetime(args.expires_at, end_of_day=True)
        except ValueError as exc:
            print(f"invalid --expires-at: {exc}", file=sys.stderr)
            return 2

    engine = create_db_engine(settings.database)
    try:
        try:
            verify_schema(engine)
        except Exception as exc:
            return _migration_failure(exc)
        factory = create_session_factory(engine)
        with factory() as session:
            try:
                created = create_api_key(
                    session,
                    tenant_id=args.tenant,
                    scope=args.scope,
                    settings=settings.auth,
                    expires_at=expires_at,
                    label=args.label,
                )
            except ValueError as exc:
                print(f"invalid key request: {exc}", file=sys.stderr)
                return 2
            session.commit()
            record = created.record
            print("API key created.")
            print(f"key_id: {record.key_id}")
            print(f"tenant_id: {record.tenant_id}")
            print(f"scope: {record.scope}")
            print(f"expires_at: {format_datetime(record.expires_at) if record.expires_at else 'never'}")
            print("")
            print(created.plaintext)
            print("")
            print(f"WARNING: {created.warning}")
            logger.info(
                "api key created via CLI",
                extra={"key_id": record.key_id, "tenant_id": record.tenant_id},
            )
    finally:
        engine.dispose()
    return 0


def _optional_datetime(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        return parse_cli_datetime(value)
    except ValueError as exc:
        raise ValueError(f"invalid {field}: {exc}") from exc


def _cmd_export(args: argparse.Namespace) -> int:
    loaded = _load(args)
    if loaded is None:
        return 2
    _configure(loaded, stream=sys.stderr)
    settings = loaded.settings

    try:
        start = _optional_datetime(args.start, "--start") or datetime(1970, 1, 1, tzinfo=UTC)
        end = _optional_datetime(args.end, "--end") or utcnow()
        if end <= start:
            raise ValueError("--end must be greater than --start")
        if args.tenant is not None and not TENANT_ID_RE.fullmatch(args.tenant):
            raise ValueError("--tenant must match tenant_<lowercase slug>")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    filters = QueryFilters(
        tenant_id=args.tenant,
        model=args.model,
        api_key_id=None,
        status=args.status,
        start=start,
        end=end,
    )
    try:
        count = export_to_path(
            settings,
            filters,
            export_format=args.format,
            output=args.output,
        )
    except ExportLimitExceeded as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except APIError as exc:
        print(f"export failed: {redact_text(exc.message)}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"export failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(f"Exported {count} rows to {args.output} ({args.format}).")
    return 0


def _cmd_retention(args: argparse.Namespace) -> int:
    loaded = _load(args)
    if loaded is None:
        return 2
    _configure(loaded, stream=sys.stderr)
    settings = loaded.settings
    days = args.days if args.days is not None else settings.retention.days
    batch_size = (
        args.batch_size if args.batch_size is not None else settings.retention.batch_size
    )
    if not 1 <= days <= 3650:
        print("--days must be between 1 and 3650", file=sys.stderr)
        return 2
    if not 1 <= batch_size <= 10_000:
        print("--batch-size must be between 1 and 10000", file=sys.stderr)
        return 2

    engine = create_db_engine(settings.database)
    try:
        try:
            verify_schema(engine)
        except Exception as exc:
            return _migration_failure(exc)
        factory = create_session_factory(engine)
        with factory() as session:
            result = run_retention(
                session,
                cutoff=retention_cutoff(days),
                batch_size=batch_size,
                dry_run=args.dry_run,
                days=days,
            )
            add_audit_event(
                session,
                action="retention.ran",
                tenant_id=None,
                actor_key_id=None,
                detail=result.to_dict(),
            )
            session.commit()
            print(json.dumps(result.to_dict(), indent=2))
    finally:
        engine.dispose()
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo

    configure_logging(level="warning", log_format="text", stream=sys.stderr)
    try:
        run_demo(args.output)
    except Exception as exc:
        print(f"demo failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "migrate":
        return _cmd_migrate(args)
    if args.command == "validate":
        return _cmd_validate(args)
    if args.command == "create-key":
        return _cmd_create_key(args)
    if args.command == "export":
        return _cmd_export(args)
    if args.command == "retention":
        return _cmd_retention(args)
    if args.command == "demo":
        return _cmd_demo(args)
    if args.command == "version":
        print(f"usage-metering {__version__}")
        return 0
    parser.error("unknown command")
    return 2