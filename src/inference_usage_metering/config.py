"""YAML configuration, environment interpolation, and validation.

The service deliberately keeps configuration small and rejects unknown keys.
Secrets are supplied through environment variables and are redacted whenever
configuration is printed.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CONFIG_ENV_VARS = ("METERING_CONFIG_FILE", "PAI_CONFIG_FILE")
ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
PASSWORD_RE = re.compile(r"(://[^:/@\s]+):([^@/\s]+)@")


class ConfigError(Exception):
    """A configuration file or environment value is invalid."""

    def __init__(self, message: str, *, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.details = details or []


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def redact_url(url: str | None) -> str | None:
    if not url:
        return url
    return PASSWORD_RE.sub(r"\1:***@", url)


def redact_text(text: str) -> str:
    return PASSWORD_RE.sub(r"\1:***@", text)


class DatabaseSettings(_Model):
    url: str = "sqlite:///./metering.db"
    echo: bool = False
    pool_size: int = Field(default=5, ge=1, le=100)
    max_overflow: int = Field(default=10, ge=0, le=100)
    pool_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    connect_timeout_seconds: int = Field(default=10, ge=1, le=120)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("database URL must not be empty")
        parsed = urlsplit(value)
        allowed = {
            "sqlite",
            "sqlite+pysqlite",
            "postgresql",
            "postgresql+psycopg",
            "postgres",
        }
        if parsed.scheme not in allowed:
            raise ValueError(
                "database URL scheme must be sqlite, sqlite+pysqlite, postgresql, "
                "postgresql+psycopg, or postgres"
            )
        return value


class ServerSettings(_Model):
    host: str = "127.0.0.1"
    port: int = Field(default=8081, ge=1, le=65535)
    keep_alive_seconds: int = Field(default=10, ge=5, le=300)
    shutdown_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_body_bytes: int = Field(default=1_048_576, ge=128, le=67_108_864)
    docs_enabled: bool = True

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("host must not be empty")
        return value


class IngestionSettings(_Model):
    max_batch_size: int = Field(default=500, ge=1, le=10_000)
    atomic_batch: bool = False
    max_metadata_bytes: int = Field(default=4096, ge=1, le=1_048_576)
    duration_mismatch_warning_ms: int = Field(default=5000, ge=0, le=600_000)
    denied_metadata_keys: list[str] = Field(default_factory=list)

    @field_validator("denied_metadata_keys")
    @classmethod
    def _validate_denied_keys(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            key = item.strip()
            if not key:
                raise ValueError("denied metadata keys must not be blank")
            cleaned.append(key)
        return cleaned


class AuthSettings(_Model):
    argon2_time_cost: int = Field(default=3, ge=1, le=20)
    argon2_memory_kib: int = Field(default=65_536, ge=8192, le=1_048_576)
    argon2_parallelism: int = Field(default=4, ge=1, le=16)
    argon2_hash_len: int = Field(default=32, ge=16, le=64)
    argon2_salt_len: int = Field(default=16, ge=8, le=64)
    last_used_update_seconds: int = Field(default=60, ge=0, le=3600)
    dummy_verify: bool = True


class AggregationSettings(_Model):
    default_page_size: int = Field(default=100, ge=1, le=10_000)
    max_page_size: int = Field(default=1000, ge=1, le=100_000)
    max_export_rows: int = Field(default=100_000, ge=1, le=5_000_000)
    export_chunk_size: int = Field(default=1000, ge=1, le=10_000)
    default_window_days: int = Field(default=30, ge=1, le=3650)

    @model_validator(mode="after")
    def _page_size_order(self) -> AggregationSettings:
        if self.default_page_size > self.max_page_size:
            raise ValueError("default_page_size must be <= max_page_size")
        return self


class RetentionSettings(_Model):
    days: int = Field(default=90, ge=1, le=3650)
    batch_size: int = Field(default=1000, ge=1, le=10_000)


class RateLimitSettings(_Model):
    enabled: bool = True
    backend: Literal["memory", "redis"] = "memory"
    redis_url: str | None = None
    ingest_per_minute: int = Field(default=6000, ge=1, le=10_000_000)
    read_per_minute: int = Field(default=1200, ge=1, le=10_000_000)
    max_buckets: int = Field(default=10_000, ge=100, le=1_000_000)
    fail_closed: bool = True
    redis_socket_timeout_seconds: float = Field(default=1.0, gt=0, le=10)


class LoggingSettings(_Model):
    level: Literal["debug", "info", "warning", "error"] = "info"
    format: Literal["json", "text"] = "json"


class AppConfig(_Model):
    service_name: str = "inference-usage-metering"
    environment: str = "production"
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    aggregation: AggregationSettings = Field(default_factory=AggregationSettings)
    retention: RetentionSettings = Field(default_factory=RetentionSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)

    @field_validator("service_name")
    @classmethod
    def _service_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("service_name must not be empty")
        return value


class MetadataSettings(_Model):
    name: str = "metering"
    labels: dict[str, str] = Field(default_factory=dict)


class ConfigDocument(_Model):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)

    api_version: Literal["pai/v1"] = Field(default="pai/v1", alias="apiVersion")
    kind: Literal["MeteringConfig"] = "MeteringConfig"
    metadata: MetadataSettings = Field(default_factory=MetadataSettings)
    spec: AppConfig = Field(default_factory=AppConfig)


@dataclass
class LoadedConfig:
    settings: AppConfig
    document: ConfigDocument
    source_path: Path | None
    errors: list[dict[str, Any]] = field(default_factory=list)

    def redacted(self) -> dict[str, Any]:
        payload = self.document.model_dump(mode="json", by_alias=True)
        spec = payload["spec"]
        spec["database"]["url"] = redact_url(spec["database"]["url"])
        redis_url = spec.get("rate_limit", {}).get("redis_url")
        if redis_url:
            spec["rate_limit"]["redis_url"] = redact_url(redis_url)
        return payload


def _format_validation_error(exc: ValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = redact_text(str(error.get("msg", "invalid value")))
        details.append(
            {
                "loc": location or "$",
                "msg": message,
                "type": str(error.get("type", "value_error")),
            }
        )
    return details


def _expand_environment(value: Any, env: Mapping[str, str], path: str) -> Any:
    if isinstance(value, dict):
        return {
            key: _expand_environment(item, env, f"{path}.{key}" if path else str(key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _expand_environment(item, env, f"{path}[{index}]")
            for index, item in enumerate(value)
        ]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        default = match.group(2)
        if name in env:
            return env[name]
        if default is not None:
            return default
        raise ConfigError(
            f"configuration references unset environment variable {name} at {path}",
            details=[{"loc": path, "msg": f"environment variable {name} is not set"}],
        )

    return ENV_PATTERN.sub(replace, value)


def _config_path(path: str | Path | None, env: Mapping[str, str]) -> Path | None:
    if path is not None:
        return Path(path).expanduser()
    for name in CONFIG_ENV_VARS:
        value = env.get(name)
        if value:
            return Path(value).expanduser()
    return None


def load_config(
    path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    host_override: str | None = None,
    port_override: int | None = None,
) -> LoadedConfig:
    """Load and validate configuration.

    Precedence is CLI override > environment > YAML file > defaults. ``path``
    is explicit when provided; otherwise ``METERING_CONFIG_FILE`` then
    ``PAI_CONFIG_FILE`` are consulted. With no path, built-in defaults are used.
    """

    env = dict(os.environ if environ is None else environ)
    source = _config_path(path, env)

    if source is None:
        raw: Any = {}
    else:
        if not source.exists():
            raise ConfigError(f"configuration file not found: {source}")
        try:
            raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            line = f" at line {mark.line + 1}" if mark is not None else ""
            raise ConfigError(f"configuration YAML is invalid{line}") from exc
        except OSError as exc:
            raise ConfigError(f"configuration file could not be read: {source}") from exc
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise ConfigError("configuration root must be a YAML mapping")

    expanded = _expand_environment(raw, env, "$")
    try:
        document = ConfigDocument.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigError("configuration validation failed", details=_format_validation_error(exc)) from exc

    data = document.spec.model_dump()
    database_url = env.get("DATABASE_URL", "").strip()
    if database_url:
        data["database"]["url"] = database_url
    if env.get("PAI_LOG_LEVEL"):
        data["logging"]["level"] = env["PAI_LOG_LEVEL"].strip().lower()
    if env.get("PAI_LOG_FORMAT"):
        data["logging"]["format"] = env["PAI_LOG_FORMAT"].strip().lower()
    if env.get("PAI_SERVICE_NAME"):
        data["service_name"] = env["PAI_SERVICE_NAME"].strip()
    if env.get("METERING_HOST"):
        data["server"]["host"] = env["METERING_HOST"].strip()
    if env.get("METERING_PORT"):
        try:
            data["server"]["port"] = int(env["METERING_PORT"])
        except ValueError as exc:
            raise ConfigError("METERING_PORT must be an integer") from exc
    if env.get("REDIS_URL"):
        data["rate_limit"]["redis_url"] = env["REDIS_URL"].strip()
    if host_override is not None:
        data["server"]["host"] = host_override
    if port_override is not None:
        data["server"]["port"] = port_override

    try:
        settings = AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            "configuration validation failed after environment override",
            details=_format_validation_error(exc),
        ) from exc

    if settings.rate_limit.backend == "redis" and not settings.rate_limit.redis_url:
        raise ConfigError(
            "rate_limit.backend is redis but no redis_url or REDIS_URL is configured"
        )

    document = ConfigDocument(
        apiVersion=document.api_version,
        kind=document.kind,
        metadata=document.metadata,
        spec=settings,
    )
    return LoadedConfig(settings=settings, document=document, source_path=source)


def public_database_url(url: str) -> str:
    """Return a database URL safe for logs and CLI output."""

    return redact_url(url) or url


__all__ = [
    "AppConfig",
    "AggregationSettings",
    "AuthSettings",
    "ConfigDocument",
    "ConfigError",
    "DatabaseSettings",
    "IngestionSettings",
    "LoadedConfig",
    "LoggingSettings",
    "RateLimitSettings",
    "RetentionSettings",
    "ServerSettings",
    "load_config",
    "public_database_url",
    "redact_text",
    "redact_url",
]