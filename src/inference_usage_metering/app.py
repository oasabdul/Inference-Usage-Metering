"""FastAPI application factory, lifecycle, health, and error handling."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from alembic.migration import MigrationContext
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import metrics
from .api import router
from .config import AppConfig, load_config
from .db import (
    SchemaMigrationError,
    create_db_engine,
    create_session_factory,
    dispose_engine,
    head_revision,
    verify_schema,
)
from .errors import APIError, error_payload
from .middleware import BodySizeLimitMiddleware, MetricsMiddleware, RequestContextMiddleware
from .ratelimit import build_rate_limiter
from .version import __version__

logger = logging.getLogger(__name__)


def _validation_details(exc: RequestValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        details.append(
            {
                "loc": location or "$",
                "msg": str(error.get("msg", "invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return details


def create_app(
    settings: AppConfig | None = None,
    *,
    engine: Engine | None = None,
    session_factory: Any | None = None,
    check_migrations: bool = True,
) -> FastAPI:
    """Build the ASGI application.

    The lifespan verifies that the database is exactly at the packaged Alembic
    head revision. Any missing migration aborts startup (fail closed).
    """

    if settings is None:
        settings = load_config().settings
    owns_engine = engine is None
    if engine is None:
        engine = create_db_engine(settings.database)
    if session_factory is None:
        session_factory = create_session_factory(engine)
    rate_limiter = build_rate_limiter(settings.rate_limit)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "service starting",
            extra={"current_revision": None},
        )
        if check_migrations:
            try:
                revision = verify_schema(engine)
            except SchemaMigrationError:
                logger.error("database schema check failed")
                raise
            except SQLAlchemyError as exc:
                logger.error(
                    "database unavailable during startup",
                    extra={"error_type": type(exc).__name__},
                )
                raise RuntimeError(
                    "database is unavailable; schema migrations could not be verified"
                ) from exc
            logger.info("database schema verified", extra={"current_revision": revision})
        try:
            yield
        finally:
            rate_limiter.close()
            if owns_engine:
                dispose_engine(engine)
            logger.info("service stopped")

    app = FastAPI(
        title="Inference Usage Metering",
        version=__version__,
        description=(
            "Idempotent, multi-tenant inference usage accounting. Only token counts "
            "and bounded operational metadata are stored; prompts and completions are "
            "never accepted."
        ),
        docs_url="/docs" if settings.server.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.server.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.rate_limiter = rate_limiter
    app.state.check_migrations = check_migrations

    # Added innermost first. The stack becomes RequestContext -> Metrics -> Body.
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.server.max_body_bytes)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestContextMiddleware)

    app.include_router(router)

    @app.exception_handler(APIError)
    async def _api_error_handler(_request: Request, exc: APIError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(
                code=exc.code,
                message=exc.message,
                error_type=exc.error_type,
                details=exc.details,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        is_invalid_json = any(error.get("type") == "json_invalid" for error in errors)
        details = _validation_details(exc)
        if is_invalid_json:
            return JSONResponse(
                status_code=400,
                content=error_payload(
                    code="invalid_json",
                    message="Request body must be valid JSON.",
                    details=details,
                ),
            )
        return JSONResponse(
            status_code=422,
            content=error_payload(
                code="validation_error",
                message="Request validation failed.",
                details=details,
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        if exc.status_code == 405:
            code = "method_not_allowed"
        message = exc.detail if isinstance(exc.detail, str) else "HTTP request failed."
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code=code, message=message),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(SQLAlchemyError)
    async def _database_error_handler(
        _request: Request, exc: SQLAlchemyError
    ) -> JSONResponse:
        logger.error(
            "database operation failed",
            extra={"error_type": type(exc).__name__},
        )
        return JSONResponse(
            status_code=503,
            content=error_payload(
                code="database_unavailable",
                message="The database is unavailable.",
                error_type="service_unavailable",
            ),
        )

    @app.exception_handler(Exception)
    async def _unexpected_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled application error",
            extra={"error_type": type(exc).__name__},
        )
        return JSONResponse(
            status_code=500,
            content=error_payload(
                code="internal_error",
                message="An internal error occurred.",
                error_type="server_error",
            ),
        )

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": settings.service_name,
            "version": __version__,
        }

    @app.get("/ready", tags=["system"])
    def ready() -> JSONResponse:
        checks: dict[str, Any] = {}
        ok = True
        current: str | None = None
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                current = MigrationContext.configure(connection).get_current_revision()
            checks["database"] = {"status": "ok"}
        except Exception as exc:
            ok = False
            checks["database"] = {
                "status": "error",
                "error_type": type(exc).__name__,
            }

        try:
            head = head_revision()
        except Exception as exc:
            ok = False
            head = None
            checks["migrations"] = {
                "status": "error",
                "error_type": type(exc).__name__,
            }
        if "migrations" not in checks:
            if current == head:
                checks["migrations"] = {
                    "status": "ok",
                    "current": current,
                    "head": head,
                }
            else:
                ok = False
                checks["migrations"] = {
                    "status": "error",
                    "current": current,
                    "head": head,
                    "message": "database schema is not at the packaged head revision",
                }

        return JSONResponse(
            status_code=200 if ok else 503,
            content={
                "status": "ok" if ok else "error",
                "service": settings.service_name,
                "version": __version__,
                "checks": checks,
            },
        )

    @app.get("/metrics", tags=["system"])
    def prometheus_metrics() -> Response:
        content, content_type = metrics.render_metrics()
        return Response(content=content, headers={"Content-Type": content_type})

    return app