"""Phase 5: duplicate groups, members, exceptions, deletion audit (SPEC §8, §9)

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("media_file", sa.Column("fingerprint_key", sa.String(80), nullable=True))
    op.create_table(
        "duplicate_group",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("category", sa.String(10), nullable=True),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("keeper_id", sa.Integer, nullable=True),
        sa.Column("keeper_by", sa.String(8), nullable=False),
        sa.Column("reclaimable", sa.Integer, nullable=False),
        sa.Column("resolution_differs", sa.Boolean, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_duplicate_group_key", "duplicate_group", ["key"])
    op.create_index("ix_duplicate_group_status", "duplicate_group", ["status", "reclaimable"])
    op.create_table(
        "duplicate_member",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("group_id", sa.Integer, sa.ForeignKey("duplicate_group.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("media_file_id", sa.Integer, nullable=False),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("mtime", sa.Float, nullable=False),
        sa.Column("dev", sa.Integer, nullable=False),
        sa.Column("inode", sa.Integer, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("full_hash", sa.String(64), nullable=True),
        sa.Column("link_target", sa.Text, nullable=True),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("specs", sa.Text, nullable=False),
        sa.Column("reasons", sa.Text, nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("result", sa.String(16), nullable=True),
    )
    op.create_index("ix_duplicate_member_group_id", "duplicate_member", ["group_id"])
    op.create_index("ix_duplicate_member_media_file_id", "duplicate_member", ["media_file_id"])
    op.create_index("ux_duplicate_member", "duplicate_member", ["group_id", "media_file_id"], unique=True)
    op.create_table(
        "duplicate_exception",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("signature", sa.String(64), nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_duplicate_exception_key", "duplicate_exception", ["key"])
    op.create_table(
        "deletion_audit",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True)),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("group_id", sa.Integer, nullable=True),
        sa.Column("keeper_path", sa.Text, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("freed", sa.Integer, nullable=False),
    )
    op.create_index("ix_deletion_audit_at", "deletion_audit", ["at"])
    op.create_index("ix_deletion_audit_group_id", "deletion_audit", ["group_id"])


def downgrade() -> None:
    for t in ("deletion_audit", "duplicate_exception", "duplicate_member", "duplicate_group"):
        op.drop_table(t)
    op.drop_column("media_file", "fingerprint_key")
