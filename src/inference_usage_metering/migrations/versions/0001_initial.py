"""Initial schema: usage events, API keys, and audit events.

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("key_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=70), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("label", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "scope IN ('ingest', 'read', 'admin')",
            name="ck_api_keys_scope",
        ),
        sa.PrimaryKeyConstraint("key_id"),
    )
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"], unique=False)
    op.create_index("ix_api_keys_created_at", "api_keys", ["created_at"], unique=False)

    op.create_table(
        "usage_events",
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=36), nullable=True),
        sa.Column("tenant_id", sa.String(length=70), nullable=False),
        sa.Column("api_key_id", sa.String(length=36), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("runtime", sa.String(length=64), nullable=True),
        sa.Column("gpu_node", sa.String(length=128), nullable=True),
        sa.Column("usage_status", sa.String(length=16), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('success', 'failed', 'cancelled', 'partial')",
            name="ck_usage_events_status",
        ),
        sa.CheckConstraint(
            "usage_status IN ('available', 'unavailable', 'partial')",
            name="ck_usage_events_usage_status",
        ),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_usage_events_input_tokens_non_negative",
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_usage_events_output_tokens_non_negative",
        ),
        sa.CheckConstraint(
            "total_tokens IS NULL OR total_tokens >= 0",
            name="ck_usage_events_total_tokens_non_negative",
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ck_usage_events_duration_non_negative",
        ),
        sa.CheckConstraint(
            "completed_at >= started_at",
            name="ck_usage_events_completed_after_started",
        ),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_usage_events_tenant_started",
        "usage_events",
        ["tenant_id", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_events_model_started",
        "usage_events",
        ["model", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_events_api_key_started",
        "usage_events",
        ["api_key_id", "started_at"],
        unique=False,
    )
    op.create_index("ix_usage_events_started_at", "usage_events", ["started_at"], unique=False)
    op.create_index(
        "ix_usage_events_status_started",
        "usage_events",
        ["status", "started_at"],
        unique=False,
    )

    op.create_table(
        "audit_events",
        sa.Column("audit_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=70), nullable=True),
        sa.Column("actor_key_id", sa.String(length=36), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("subject_key_id", sa.String(length=36), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("audit_id"),
    )
    op.create_index(
        "ix_audit_events_created_at", "audit_events", ["created_at"], unique=False
    )
    op.create_index("ix_audit_events_tenant_id", "audit_events", ["tenant_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_audit_events_tenant_id", table_name="audit_events")
    op.drop_index("ix_audit_events_created_at", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("ix_usage_events_status_started", table_name="usage_events")
    op.drop_index("ix_usage_events_started_at", table_name="usage_events")
    op.drop_index("ix_usage_events_api_key_started", table_name="usage_events")
    op.drop_index("ix_usage_events_model_started", table_name="usage_events")
    op.drop_index("ix_usage_events_tenant_started", table_name="usage_events")
    op.drop_table("usage_events")

    op.drop_index("ix_api_keys_created_at", table_name="api_keys")
    op.drop_index("ix_api_keys_tenant_id", table_name="api_keys")
    op.drop_table("api_keys")