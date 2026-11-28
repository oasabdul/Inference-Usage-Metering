"""Database engines, sessions, and fail-closed Alembic schema checks."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import DatabaseSettings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class SchemaMigrationError(RuntimeError):
    """The database schema is missing or behind the packaged revision."""


def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def is_sqlite_url(url: str) -> bool:
    return normalize_database_url(url).startswith("sqlite")


def _is_memory_sqlite(url: str) -> bool:
    return url in {"sqlite://", "sqlite:///:memory:", "sqlite+pysqlite:///:memory:"}


def create_db_engine(settings: DatabaseSettings) -> Engine:
    url = normalize_database_url(settings.url)
    if url.startswith("sqlite"):
        connect_args: dict[str, object] = {
            "check_same_thread": False,
            "timeout": settings.pool_timeout_seconds,
        }
        kwargs: dict[str, object] = {
            "connect_args": connect_args,
            "echo": settings.echo,
        }
        if _is_memory_sqlite(url):
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
            cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA foreign_keys=ON")
            finally:
                cursor.close()

        return engine

    if url.startswith("postgresql"):
        return create_engine(
            url,
            echo=settings.echo,
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_timeout=settings.pool_timeout_seconds,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": settings.connect_timeout_seconds,
                # PostgreSQL date_trunc uses the session time zone. Pin UTC at
                # connection startup so daily/monthly buckets are deterministic.
                "options": "-c timezone=UTC",
            },
        )

    raise ValueError("unsupported database URL scheme")


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def alembic_config(url: str | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["configure_logger"] = False
    if url:
        # ConfigParser treats percent signs specially in values.
        config.set_main_option("sqlalchemy.url", normalize_database_url(url).replace("%", "%%"))
    return config


def run_migrations(url: str, revision: str = "head") -> None:
    config = alembic_config(url)
    command.upgrade(config, revision)


def upgrade_database(url: str) -> None:
    """Alias used by tests and operational scripts."""

    run_migrations(url, "head")


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


@lru_cache(maxsize=1)
def head_revision() -> str:
    config = alembic_config()
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    if head is None:
        raise SchemaMigrationError("no migration revisions are packaged")
    return head


def verify_schema(engine: Engine) -> str:
    """Fail closed unless the database is exactly at the packaged head revision."""

    head = head_revision()
    current = current_revision(engine)
    if current != head:
        if current is None:
            raise SchemaMigrationError(
                "database schema is not migrated; run 'usage-metering migrate --config CONFIG'"
            )
        raise SchemaMigrationError(
            f"database schema revision {current} does not match required head {head}; "
            "run 'usage-metering migrate --config CONFIG'"
        )
    return current


def dispose_engine(engine: Engine) -> None:
    engine.dispose()