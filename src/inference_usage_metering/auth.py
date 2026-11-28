"""Bearer/X-API-Key authentication and scope enforcement."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from . import metrics
from .config import AppConfig
from .deps import get_session, get_settings
from .errors import APIError
from .ids import parse_api_key
from .logging_setup import set_tenant_context
from .models import ApiKey
from .security import perform_dummy_verify, verify_api_key
from .timeutils import utcnow

logger = logging.getLogger(__name__)

BEARER_REALM_HEADERS = {"WWW-Authenticate": 'Bearer realm="usage-metering"'}


@dataclass(frozen=True)
class Principal:
    key_id: str
    tenant_id: str
    scope: str


def _extract_credential(request: Request) -> str:
    authorization = request.headers.get("authorization")
    if authorization:
        scheme, separator, credential = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not credential.strip():
            raise APIError(
                401,
                "malformed_api_key",
                "Authorization header must use the Bearer scheme.",
                error_type="authentication_error",
                headers=BEARER_REALM_HEADERS,
            )
        return credential.strip()
    api_key = request.headers.get("x-api-key")
    if api_key and api_key.strip():
        return api_key.strip()
    raise APIError(
        401,
        "missing_api_key",
        "An API key is required. Use 'Authorization: Bearer <key>' or 'X-API-Key'.",
        error_type="authentication_error",
        headers=BEARER_REALM_HEADERS,
    )


def _authentication_failure(
    reason: str,
    *,
    code: str = "invalid_api_key",
    message: str = "The API key is invalid.",
    key_id: str | None = None,
) -> APIError:
    metrics.AUTH_FAILURES.labels(reason=reason).inc()
    logger.warning(
        "authentication failed",
        extra={"reason": reason, "key_id": key_id},
    )
    return APIError(
        401,
        code,
        message,
        error_type="authentication_error",
        headers=BEARER_REALM_HEADERS,
    )


def authenticate(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[AppConfig, Depends(get_settings)],
) -> Principal:
    try:
        credential = _extract_credential(request)
    except APIError:
        metrics.AUTH_FAILURES.labels(reason="missing_or_malformed").inc()
        logger.warning(
            "authentication failed",
            extra={"reason": "missing_or_malformed"},
        )
        raise

    parsed = parse_api_key(credential)
    if parsed is None:
        metrics.AUTH_FAILURES.labels(reason="malformed_key").inc()
        logger.warning("authentication failed", extra={"reason": "malformed_key"})
        raise _authentication_failure(
            "malformed_key",
            code="malformed_api_key",
            message="The API key is malformed.",
        )

    key_id, _secret = parsed
    record = session.get(ApiKey, key_id)
    if record is None:
        if settings.auth.dummy_verify:
            perform_dummy_verify(credential, settings.auth)
        raise _authentication_failure("unknown_key", key_id=key_id)

    if not verify_api_key(credential, record.key_hash, settings.auth):
        raise _authentication_failure("invalid_secret", key_id=key_id)

    now = utcnow()
    if record.revoked_at is not None:
        raise _authentication_failure(
            "revoked_key",
            code="api_key_revoked",
            message="The API key has been revoked.",
            key_id=key_id,
        )
    if record.expires_at is not None and record.expires_at <= now:
        raise _authentication_failure(
            "expired_key",
            code="api_key_expired",
            message="The API key has expired.",
            key_id=key_id,
        )

    interval = settings.auth.last_used_update_seconds
    if interval > 0 and (
        record.last_used_at is None or (now - record.last_used_at).total_seconds() >= interval
    ):
        record.last_used_at = now
        session.commit()

    principal = Principal(key_id=record.key_id, tenant_id=record.tenant_id, scope=record.scope)
    request.state.principal = principal
    set_tenant_context(principal.tenant_id)
    return principal


def require_scope(*allowed: str) -> Callable[..., Principal]:
    """Build a dependency that accepts the listed scopes; admin always passes."""

    def dependency(
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Principal:
        if principal.scope == "admin" or principal.scope in allowed:
            return principal
        required = " or ".join(allowed)
        raise APIError(
            403,
            "insufficient_scope",
            f"This API key requires the {required} scope.",
            error_type="permission_error",
        )

    return dependency