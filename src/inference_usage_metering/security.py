"""Argon2id API-key hashing, key lifecycle, and audit records."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import AuthSettings
from .ids import (
    is_valid_key_id,
    is_valid_tenant_id,
    new_audit_id,
    new_key_id,
)
from .models import ApiKey, AuditEvent
from .timeutils import ensure_utc, format_datetime, utcnow

Scope = Literal["ingest", "read", "admin"]
SCOPES: tuple[str, ...] = ("ingest", "read", "admin")
KEY_SHOWN_ONCE_WARNING = (
    "This API key is shown only once. Store it in a secret manager now; "
    "the server stores only its Argon2id hash."
)


@dataclass(frozen=True)
class KeyMaterial:
    key_id: str
    plaintext: str
    key_hash: str


@dataclass(frozen=True)
class CreatedApiKey:
    record: ApiKey
    plaintext: str

    @property
    def warning(self) -> str:
        return KEY_SHOWN_ONCE_WARNING


def _hasher(
    time_cost: int,
    memory_cost: int,
    parallelism: int,
    hash_len: int,
    salt_len: int,
) -> PasswordHasher:
    return PasswordHasher(
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        salt_len=salt_len,
    )


def hash_api_key(plaintext: str, settings: AuthSettings) -> str:
    hasher = _hasher(
        settings.argon2_time_cost,
        settings.argon2_memory_kib,
        settings.argon2_parallelism,
        settings.argon2_hash_len,
        settings.argon2_salt_len,
    )
    return hasher.hash(plaintext)


def verify_api_key(plaintext: str, key_hash: str, settings: AuthSettings) -> bool:
    """Verify an Argon2id hash. Never raises for a mismatch or corrupt hash."""

    hasher = _hasher(
        settings.argon2_time_cost,
        settings.argon2_memory_kib,
        settings.argon2_parallelism,
        settings.argon2_hash_len,
        settings.argon2_salt_len,
    )
    try:
        return hasher.verify(key_hash, plaintext)
    except (VerificationError, InvalidHashError):
        return False


@lru_cache(maxsize=16)
def _dummy_hash(
    time_cost: int,
    memory_cost: int,
    parallelism: int,
    hash_len: int,
    salt_len: int,
) -> str:
    hasher = _hasher(time_cost, memory_cost, parallelism, hash_len, salt_len)
    return hasher.hash("not-a-real-api-key")


def perform_dummy_verify(plaintext: str, settings: AuthSettings) -> None:
    """Burn comparable CPU time for unknown key IDs to reduce enumeration signals."""

    digest = _dummy_hash(
        settings.argon2_time_cost,
        settings.argon2_memory_kib,
        settings.argon2_parallelism,
        settings.argon2_hash_len,
        settings.argon2_salt_len,
    )
    verify_api_key(plaintext, digest, settings)


def generate_key_material(settings: AuthSettings) -> KeyMaterial:
    key_id = new_key_id()
    plaintext = f"{key_id}.{secrets.token_urlsafe(32)}"
    return KeyMaterial(key_id=key_id, plaintext=plaintext, key_hash=hash_api_key(plaintext, settings))


def api_key_to_dict(record: ApiKey) -> dict[str, Any]:
    """Public representation. The hash and plaintext are never included."""

    return {
        "key_id": record.key_id,
        "tenant_id": record.tenant_id,
        "scope": record.scope,
        "label": record.label,
        "created_at": format_datetime(record.created_at),
        "expires_at": format_datetime(record.expires_at) if record.expires_at else None,
        "revoked_at": format_datetime(record.revoked_at) if record.revoked_at else None,
        "last_used_at": format_datetime(record.last_used_at) if record.last_used_at else None,
    }


def add_audit_event(
    session: Session,
    *,
    action: str,
    tenant_id: str | None,
    actor_key_id: str | None,
    subject_key_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        audit_id=new_audit_id(),
        tenant_id=tenant_id,
        actor_key_id=actor_key_id,
        action=action,
        subject_key_id=subject_key_id,
        detail=detail or {},
        created_at=utcnow(),
    )
    session.add(event)
    return event


def create_api_key(
    session: Session,
    *,
    tenant_id: str,
    scope: str,
    settings: AuthSettings,
    expires_at: datetime | None = None,
    label: str | None = None,
    actor_key_id: str | None = None,
) -> CreatedApiKey:
    if not is_valid_tenant_id(tenant_id):
        raise ValueError(
            "tenant must match ^tenant_[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$"
        )
    if scope not in SCOPES:
        raise ValueError("scope must be one of: ingest, read, admin")
    if expires_at is not None:
        expires_at = ensure_utc(expires_at, field="expires_at")
        if expires_at <= utcnow():
            raise ValueError("expires_at must be in the future")
    if label is not None:
        label = label.strip() or None
        if label is not None and (len(label) > 128 or any(ord(ch) < 32 for ch in label)):
            raise ValueError("label must be at most 128 printable characters")

    material = generate_key_material(settings)
    record = ApiKey(
        key_id=material.key_id,
        tenant_id=tenant_id,
        scope=scope,
        key_hash=material.key_hash,
        label=label,
        created_at=utcnow(),
        expires_at=expires_at,
        revoked_at=None,
        last_used_at=None,
    )
    session.add(record)
    add_audit_event(
        session,
        action="key.created",
        tenant_id=tenant_id,
        actor_key_id=actor_key_id,
        subject_key_id=record.key_id,
        detail={
            "scope": scope,
            "expires_at": format_datetime(expires_at) if expires_at else None,
            "created_via": "api" if actor_key_id else "cli",
        },
    )
    session.flush()
    return CreatedApiKey(record=record, plaintext=material.plaintext)


def revoke_api_key(
    session: Session,
    *,
    key_id: str,
    actor_key_id: str | None,
) -> tuple[ApiKey, bool]:
    if not is_valid_key_id(key_id):
        raise LookupError("API key not found")
    record = session.scalar(select(ApiKey).where(ApiKey.key_id == key_id))
    if record is None:
        raise LookupError("API key not found")
    if record.revoked_at is not None:
        return record, False
    record.revoked_at = utcnow()
    add_audit_event(
        session,
        action="key.revoked",
        tenant_id=record.tenant_id,
        actor_key_id=actor_key_id,
        subject_key_id=record.key_id,
        detail={"previous_scope": record.scope},
    )
    session.flush()
    return record, True