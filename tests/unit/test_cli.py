from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from inference_usage_metering.cli import main
from inference_usage_metering.config import AppConfig
from inference_usage_metering.db import create_db_engine, verify_schema
from inference_usage_metering.ids import new_event_id
from inference_usage_metering.models import ApiKey, AuditEvent, UsageEvent
from inference_usage_metering.security import verify_api_key

EXAMPLES_CONFIG = Path(__file__).resolve().parents[2] / "examples" / "config.yaml"


@pytest.fixture(autouse=True)
def _quiet_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAI_LOG_LEVEL", "error")
    monkeypatch.setenv("PAI_LOG_FORMAT", "text")


def test_version_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == "usage-metering 0.1.0"


def test_validate_json_success(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate", "--config", str(EXAMPLES_CONFIG), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is True
    assert payload["apiVersion"] == "pai/v1"
    assert payload["spec"]["database"]["url"]


def test_validate_invalid_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "bad.yaml"
    config.write_text(
        "apiVersion: pai/v1\nkind: MeteringConfig\nmetadata:\n  name: x\n"
        "spec:\n  unknown_setting: true\n",
        encoding="utf-8",
    )
    assert main(["validate", "--config", str(config), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    assert payload["errors"]


def test_migrate_command_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database = tmp_path / "cli-migrate.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    assert main(["migrate", "--config", str(EXAMPLES_CONFIG)]) == 0
    assert main(["migrate", "--config", str(EXAMPLES_CONFIG)]) == 0
    out = capsys.readouterr().out
    assert "Migrated" in out
    engine = create_db_engine(AppConfig().database.model_copy(update={"url": f"sqlite:///{database}"}))
    try:
        assert verify_schema(engine) == "0001_initial"
    finally:
        engine.dispose()


def test_create_key_prints_once_and_stores_hash(
    settings: AppConfig,
    database: str,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", settings.database.url)
    assert (
        main(
            [
                "create-key",
                "--config",
                str(EXAMPLES_CONFIG),
                "--tenant",
                "tenant_acme",
                "--scope",
                "ingest",
                "--label",
                "cli-test",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    matches = re.findall(r"^key_[0-9a-f]{32}\.[A-Za-z0-9_-]+$", captured.out, re.MULTILINE)
    assert len(matches) == 1
    plaintext = matches[0]
    assert captured.out.count(plaintext) == 1
    assert plaintext not in captured.err
    assert "shown only once" in captured.out
    key_id = plaintext.split(".", 1)[0]
    record = db_session.get(ApiKey, key_id)
    assert record is not None
    assert record.key_hash.startswith("$argon2id$")
    assert plaintext not in record.key_hash
    assert verify_api_key(plaintext, record.key_hash, settings.auth)
    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "key.created", AuditEvent.subject_key_id == key_id
        )
    )
    assert audit is not None


@pytest.mark.parametrize(
    ("flag", "value", "message"),
    [
        ("--days", "0", "--days must be between 1 and 3650"),
        ("--days", "3651", "--days must be between 1 and 3650"),
        ("--batch-size", "0", "--batch-size must be between 1 and 10000"),
        ("--batch-size", "10001", "--batch-size must be between 1 and 10000"),
    ],
)
def test_retention_cli_rejects_out_of_range_overrides(
    flag: str,
    value: str,
    message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        main(["retention", "--config", str(EXAMPLES_CONFIG), flag, value]) == 2
    )
    captured = capsys.readouterr()
    assert message in captured.err


def test_export_cli(
    settings: AppConfig,
    database: str,
    db_session: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", settings.database.url)
    now = datetime.now(UTC) - timedelta(minutes=5)
    db_session.add(
        UsageEvent(
            event_id=new_event_id(),
            request_id=None,
            tenant_id="tenant_acme",
            api_key_id="key_" + "a" * 32,
            model="chat",
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            started_at=now,
            completed_at=now + timedelta(seconds=1),
            duration_ms=1000,
            status="success",
            runtime="vllm",
            gpu_node=None,
            usage_status="available",
            event_metadata={"cli": "test"},
            received_at=now,
        )
    )
    db_session.commit()
    output = tmp_path / "export.csv"
    assert (
        main(
            [
                "export",
                "--config",
                str(EXAMPLES_CONFIG),
                "--format",
                "csv",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    lines = output.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("event_id,request_id,tenant_id")
    assert len(lines) == 2
    assert "Exported 1 rows" in capsys.readouterr().out