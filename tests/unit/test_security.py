from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from inference_usage_metering.config import AppConfig
from inference_usage_metering.ids import API_KEY_RE, is_valid_tenant_id
from inference_usage_metering.models import ApiKey, AuditEvent
from inference_usage_metering.security import (
    api_key_to_dict,
    create_api_key,
    hash_api_key,
    perform_dummy_verify,
    revoke_api_key,
    verify_api_key,
)
from inference_usage_metering.timeutils import utcnow


def test_create_key_stores_only_argon2id_hash(
    settings: AppConfig, db_session: Any
) -> None:
    created = create_api_key(
        db_session,
        tenant_id="tenant_acme",
        scope="ingest",
        settings=settings.auth,
        label="test key",
    )
    db_session.commit()

    assert API_KEY_RE.fullmatch(created.plaintext)
    assert created.plaintext.startswith(created.record.key_id + ".")
    assert created.record.key_hash.startswith("$argon2id$")
    assert created.plaintext not in created.record.key_hash
    record = db_session.get(ApiKey, created.record.key_id)
    assert record is not None
    assert record.key_hash != created.plaintext
    assert verify_api_key(created.plaintext, record.key_hash, settings.auth)
    assert not verify_api_key(created.plaintext + "x", record.key_hash, settings.auth)

    audit = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "key.created"))
    assert audit is not None
    assert audit.subject_key_id == created.record.key_id
    assert created.plaintext not in str(audit.detail)


def test_invalid_stored_hash_fails_closed(settings: AppConfig) -> None:
    assert not verify_api_key("key_" + "0" * 32 + "." + "x" * 32, "not-a-hash", settings.auth)


def test_hash_uses_unique_salts(settings: AppConfig) -> None:
    plaintext = "key_" + "a" * 32 + ".abcdefghijklmnopqrstuvwxyz0123456789ABCDE"
    first = hash_api_key(plaintext, settings.auth)
    second = hash_api_key(plaintext, settings.auth)
    assert first != second
    assert verify_api_key(plaintext, first, settings.auth)
    assert verify_api_key(plaintext, second, settings.auth)


@pytest.mark.parametrize(
    ("tenant", "scope"),
    [
        ("acme", "ingest"),
        ("tenant_a", "ingest"),
        ("tenant_acme", "root"),
    ],
)
def test_invalid_key_requests_rejected(
    settings: AppConfig, db_session: Any, tenant: str, scope: str
) -> None:
    with pytest.raises(ValueError):
        create_api_key(
            db_session,
            tenant_id=tenant,
            scope=scope,
            settings=settings.auth,
        )


def test_past_expiry_rejected(settings: AppConfig, db_session: Any) -> None:
    with pytest.raises(ValueError, match="future"):
        create_api_key(
            db_session,
            tenant_id="tenant_acme",
            scope="read",
            settings=settings.auth,
            expires_at=utcnow() - timedelta(minutes=1),
        )


def test_revoke_is_idempotent_and_audited(settings: AppConfig, db_session: Any) -> None:
    created = create_api_key(
        db_session,
        tenant_id="tenant_acme",
        scope="read",
        settings=settings.auth,
    )
    db_session.commit()

    record, changed = revoke_api_key(
        db_session, key_id=created.record.key_id, actor_key_id=None
    )
    assert changed is True
    assert record.revoked_at is not None
    db_session.commit()

    record_again, changed_again = revoke_api_key(
        db_session, key_id=created.record.key_id, actor_key_id=None
    )
    assert changed_again is False
    assert record_again.revoked_at is not None

    audits = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "key.revoked",
            AuditEvent.subject_key_id == created.record.key_id,
        )
    ).all()
    assert len(audits) == 1

    with pytest.raises(LookupError):
        revoke_api_key(db_session, key_id="key_" + "f" * 32, actor_key_id=None)


def test_public_dict_never_contains_hash(settings: AppConfig, db_session: Any) -> None:
    created = create_api_key(
        db_session,
        tenant_id="tenant_acme",
        scope="admin",
        settings=settings.auth,
        label="label",
    )
    payload = api_key_to_dict(created.record)
    assert "key_hash" not in payload
    assert "api_key" not in payload
    assert payload["key_id"] == created.record.key_id
    assert payload["scope"] == "admin"


def test_tenant_validator_boundaries() -> None:
    assert is_valid_tenant_id("tenant_abc")
    assert is_valid_tenant_id("tenant_a-b")
    assert not is_valid_tenant_id("tenant_ab")
    assert not is_valid_tenant_id("tenant_a")
    assert not is_valid_tenant_id("tenant_ACME")
    assert not is_valid_tenant_id("tenant_acme-")


def test_dummy_verify_does_not_raise(settings: AppConfig) -> None:
    perform_dummy_verify("key_" + "0" * 32 + "." + "x" * 32, settings.auth)