"""Identifier formats and generators.

Identifiers are public values. They are never used as secrets. See
``CONVENTIONS.md`` for the collection-wide formats.
"""

from __future__ import annotations

import re
import secrets

EVENT_ID_RE = re.compile(r"^evt_[0-9a-f]{32}$")
REQUEST_ID_RE = re.compile(r"^req_[0-9a-f]{32}$")
KEY_ID_RE = re.compile(r"^key_[0-9a-f]{32}$")
TENANT_ID_RE = re.compile(r"^tenant_[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
AUDIT_ID_RE = re.compile(r"^aud_[0-9a-f]{32}$")

# The plaintext API key is ``key_<32 hex>.<url-safe secret>``. Only the key ID
# is stored in the clear so that a request can locate the Argon2id hash.
API_KEY_RE = re.compile(r"^key_[0-9a-f]{32}\.[A-Za-z0-9_-]{20,128}$")


def new_event_id() -> str:
    return f"evt_{secrets.token_hex(16)}"


def new_request_id() -> str:
    return f"req_{secrets.token_hex(16)}"


def new_key_id() -> str:
    return f"key_{secrets.token_hex(16)}"


def new_audit_id() -> str:
    return f"aud_{secrets.token_hex(16)}"


def is_valid_event_id(value: str) -> bool:
    return bool(EVENT_ID_RE.fullmatch(value))


def is_valid_request_id(value: str) -> bool:
    return bool(REQUEST_ID_RE.fullmatch(value))


def is_valid_key_id(value: str) -> bool:
    return bool(KEY_ID_RE.fullmatch(value))


def is_valid_tenant_id(value: str) -> bool:
    return bool(TENANT_ID_RE.fullmatch(value))


def parse_api_key(value: str) -> tuple[str, str] | None:
    """Return ``(key_id, secret)`` for a syntactically valid key, else ``None``.

    The returned key ID may be logged. The secret must never be logged.
    """

    if not API_KEY_RE.fullmatch(value):
        return None
    key_id, secret = value.split(".", 1)
    return key_id, secret