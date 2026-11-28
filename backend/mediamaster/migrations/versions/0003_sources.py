"""provider_cache, source_state and source_credential tables

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_cache",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("source_id", sa.String(16), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("etag", sa.String(200), nullable=True),
        sa.Column("last_modified", sa.String(64), nullable=True),
        sa.Column("fetched_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
    )
    op.create_index("ix_provider_cache_source_id", "provider_cache", ["source_id"])
    op.create_index("ix_provider_cache_fetched_at", "provider_cache", ["fetched_at"])
    op.create_table(
        "source_state",
        sa.Column("source_id", sa.String(16), primary_key=True),
        sa.Column("rate_factor", sa.Float(), nullable=False),
        sa.Column("paused_until", sa.Float(), nullable=True),
        sa.Column("pause_reason", sa.Text(), nullable=True),
        sa.Column("last_429_at", sa.Float(), nullable=True),
        sa.Column("last_raise_at", sa.Float(), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("circuit_open_until", sa.Float(), nullable=True),
        sa.Column("cap_day", sa.String(10), nullable=True),
        sa.Column("cap_count", sa.Integer(), nullable=False),
        sa.Column("titles_dump_at", sa.Float(), nullable=True),
        sa.Column("last_request_at", sa.Float(), nullable=True),
    )
    op.create_table(
        "source_credential",
        sa.Column("source_id", sa.String(16), primary_key=True),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("source_credential")
    op.drop_table("source_state")
    op.drop_index("ix_provider_cache_fetched_at", "provider_cache")
    op.drop_index("ix_provider_cache_source_id", "provider_cache")
    op.drop_table("provider_cache")
