"""watch_rule, media_file and parsed_name tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "watch_rule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False, unique=True),
        sa.Column("category_hint", sa.String(10), nullable=False),
        sa.Column("recursive", sa.Boolean(), nullable=False),
        sa.Column("target_library_id", sa.Integer(), nullable=True),
        sa.Column("action_mode", sa.String(10), nullable=False),
        sa.Column("include_extensions", sa.Text(), nullable=False),
        sa.Column("ignore_patterns", sa.Text(), nullable=False),
        sa.Column("min_size_bytes", sa.Integer(), nullable=False),
        sa.Column("stability_seconds", sa.Integer(), nullable=False),
        sa.Column("rescan_minutes", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_scan_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "media_file",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "watch_rule_id",
            sa.Integer(),
            sa.ForeignKey("watch_rule.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("path", sa.Text(), nullable=False, unique=True),
        sa.Column("unit_path", sa.Text(), nullable=False),
        sa.Column("unit_kind", sa.String(10), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column(
            "parent_id",
            sa.Integer(),
            sa.ForeignKey("media_file.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("dev", sa.Integer(), nullable=False),
        sa.Column("inode", sa.Integer(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("mtime", sa.Float(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=True),
        sa.Column("full_hash", sa.String(64), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("state_reason", sa.Text(), nullable=True),
        sa.Column("category", sa.String(10), nullable=True),
        sa.Column("classify_rule", sa.String(16), nullable=True),
        sa.Column("anime_score", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("gone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_media_file_watch_rule_id", "media_file", ["watch_rule_id"])
    op.create_index("ix_media_file_unit_path", "media_file", ["unit_path"])
    op.create_index("ix_media_file_state_role", "media_file", ["state", "role"])
    op.create_index("ix_media_file_dev_inode", "media_file", ["dev", "inode"])
    op.create_table(
        "parsed_name",
        sa.Column(
            "media_file_id",
            sa.Integer(),
            sa.ForeignKey("media_file.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("parser_version", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("season", sa.Integer(), nullable=True),
        sa.Column("data", sa.Text(), nullable=False),
    )
    op.create_index("ix_parsed_name_title", "parsed_name", ["title"])


def downgrade() -> None:
    op.drop_table("parsed_name")
    op.drop_table("media_file")
    op.drop_table("watch_rule")
