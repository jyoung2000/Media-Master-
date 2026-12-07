"""Share links (jShare built in).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-06

`share`: one row per share link. A link names the file by its media_file uid (and, as a second
proof, its fingerprint), not by its path, so compressing, sorting, moving or renaming the file in
mediaMaster never breaks the link. `expires_at` NULL = a permanent link.

The downgrade drops the table. No media file row is touched either way.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "share",
        sa.Column("token", sa.String(24), primary_key=True),
        sa.Column("file_uid", sa.String(32), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("src_path", sa.Text(), nullable=False),
        sa.Column("src_size", sa.Integer(), nullable=True),
        sa.Column("src_mtime", sa.Float(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("progress", sa.Float(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("mode", sa.String(12), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration", sa.Float(), nullable=True),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("thumb_w", sa.Integer(), nullable=True),
        sa.Column("thumb_h", sa.Integer(), nullable=True),
        sa.Column("preview", sa.String(8), nullable=True),
        sa.Column("options", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("meta", sa.Text(), nullable=True),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_share_file_uid", "share", ["file_uid"])


def downgrade() -> None:
    op.drop_index("ix_share_file_uid", table_name="share")
    op.drop_table("share")
