"""Suspicious files: the Security tab's findings.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-30

`suspicious_files`: one row per file the security scan flagged, with the rule that matched, its
severity, the plain words shown to the user, the file's own dates and when mediaMaster first saw
it. Heuristics only: no signature database and no new dependency.

The downgrade drops the table. No media file row is touched either way.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "suspicious_files",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False, unique=True),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("mtime", sa.Float(), nullable=False),
        sa.Column("ctime", sa.Float(), nullable=False),
        sa.Column("rule", sa.String(24), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
    )
    op.create_index("ix_suspicious_files_status_severity", "suspicious_files", ["status", "severity"])


def downgrade() -> None:
    op.drop_index("ix_suspicious_files_status_severity", table_name="suspicious_files")
    op.drop_table("suspicious_files")
