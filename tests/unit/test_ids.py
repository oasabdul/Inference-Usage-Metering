from __future__ import annotations

import re

from inference_usage_metering.ids import (
    new_audit_id,
    new_event_id,
    new_key_id,
    new_request_id,
    parse_api_key,
)


def test_generated_identifier_formats() -> None:
    assert re.fullmatch(r"evt_[0-9a-f]{32}", new_event_id())
    assert re.fullmatch(r"req_[0-9a-f]{32}", new_request_id())
    assert re.fullmatch(r"key_[0-9a-f]{32}", new_key_id())
    assert re.fullmatch(r"aud_[0-9a-f]{32}", new_audit_id())


def test_parse_api_key_requires_expected_shape() -> None:
    key_id = new_key_id()
    plaintext = key_id + ".abcdefghijklmnopqrstuvwxyz_0123456789"
    assert parse_api_key(plaintext) == (
        key_id,
        "abcdefghijklmnopqrstuvwxyz_0123456789",
    )
    assert parse_api_key("not-a-key") is None
    assert parse_api_key(key_id) is None
    assert parse_api_key(key_id + ".short") is None