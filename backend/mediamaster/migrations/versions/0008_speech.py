"""Phase 7: spoken-language detection results (SPEC §7)

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "speech_detection",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("media_file_id", sa.Integer,
                  sa.ForeignKey("media_file.id", ondelete="CASCADE"), nullable=False),
        sa.Column("track", sa.Integer, nullable=False),
        sa.Column("probe_key", sa.String(80), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("language", sa.String(8), nullable=True),
        sa.Column("confidence", sa.Float, nullable=False, server_default="0"),
        sa.Column("detail", sa.Text, nullable=False, server_default="{}"),
        sa.Column("engine", sa.String(32), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ux_speech_detection", "speech_detection", ["media_file_id", "track"],
                    unique=True)


def downgrade() -> None:
    op.drop_index("ux_speech_detection", "speech_detection")
    op.drop_table("speech_detection")
