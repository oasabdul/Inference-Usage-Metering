from __future__ import annotations

from pathlib import Path

import pytest

from inference_usage_metering.config import (
    ConfigError,
    load_config,
    public_database_url,
    redact_text,
    redact_url,
)

EXAMPLES_CONFIG = Path(__file__).resolve().parents[2] / "examples" / "config.yaml"


def test_load_example_config_with_defaults() -> None:
    loaded = load_config(EXAMPLES_CONFIG, environ={})
    assert loaded.settings.server.port == 8081
    assert loaded.settings.database.url == "sqlite:///./metering.db"
    assert loaded.settings.auth.argon2_time_cost == 3
    assert loaded.settings.retention.days == 90
    assert loaded.document.api_version == "pai/v1"


def test_environment_overrides_config() -> None:
    loaded = load_config(
        EXAMPLES_CONFIG,
        environ={
            "DATABASE_URL": "postgresql://meter:secret@db.example:5432/meter",
            "PAI_LOG_LEVEL": "debug",
            "PAI_LOG_FORMAT": "text",
            "PAI_SERVICE_NAME": "metering-prod",
            "METERING_PORT": "19090",
        },
    )
    assert loaded.settings.database.url == "postgresql://meter:secret@db.example:5432/meter"
    assert loaded.settings.logging.level == "debug"
    assert loaded.settings.logging.format == "text"
    assert loaded.settings.service_name == "metering-prod"
    assert loaded.settings.server.port == 19090
    assert "secret" not in str(loaded.redacted())


def test_cli_overrides_environment(tmp_path: Path) -> None:
    loaded = load_config(
        EXAMPLES_CONFIG,
        environ={"METERING_HOST": "192.0.2.10", "METERING_PORT": "9000"},
        host_override="127.0.0.2",
        port_override=9100,
    )
    assert loaded.settings.server.host == "127.0.0.2"
    assert loaded.settings.server.port == 9100
    assert tmp_path.exists()


def test_interpolation_and_unset_variable(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        """
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: interpolated
spec:
  database:
    url: ${TEST_DATABASE_URL}
""".strip(),
        encoding="utf-8",
    )
    loaded = load_config(config, environ={"TEST_DATABASE_URL": "sqlite:///./x.db"})
    assert loaded.settings.database.url == "sqlite:///./x.db"

    with pytest.raises(ConfigError, match="unset environment variable"):
        load_config(config, environ={})


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        """
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: bad
spec:
  database:
    url: sqlite:///./x.db
    surprise: true
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as excinfo:
        load_config(config, environ={})
    assert any("surprise" in detail["loc"] for detail in excinfo.value.details)


def test_wrong_api_version_rejected(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "apiVersion: pai/v2\nkind: MeteringConfig\nmetadata:\n  name: x\nspec: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="validation failed"):
        load_config(config, environ={})


def test_missing_config_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml", environ={})


def test_redis_backend_requires_url(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        """
apiVersion: pai/v1
kind: MeteringConfig
metadata:
  name: redis
spec:
  rate_limit:
    backend: redis
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="redis_url"):
        load_config(config, environ={})


def test_redaction_helpers() -> None:
    url = "postgresql://meter:supersecret@db.example:5432/meter"
    assert redact_url(url) == "postgresql://meter:***@db.example:5432/meter"
    assert "supersecret" not in redact_text(f"failed for {url}")
    assert public_database_url("sqlite:///./metering.db") == "sqlite:///./metering.db"


def test_invalid_yaml_does_not_echo_content(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("spec: [unclosed\n  password: supersecret\n", encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_config(config, environ={})
    assert "supersecret" not in str(excinfo.value)