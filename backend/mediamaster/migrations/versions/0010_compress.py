"""Phase 9: Compress (compress_jobs, compress_candidates, journal_op.unit)

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-29

`journal_op.unit` is the compress job id: it groups one file's rows (quarantine of the
original, swap_in of the new file) for History's per-file restore, because images and some
videos have no media_file row. No backfill.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "compress_jobs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("candidate_id", sa.Integer, nullable=False),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("out_path", sa.Text, nullable=False),
        sa.Column("part_path", sa.Text, nullable=True),
        sa.Column("status", sa.String(14), nullable=False),
        sa.Column("encoder", sa.String(16), nullable=True),
        sa.Column("preset", sa.String(12), nullable=True),
        sa.Column("codec", sa.String(8), nullable=True),
        sa.Column("src_codec", sa.String(16), nullable=True),
        sa.Column("src_bytes", sa.Integer, nullable=True),
        sa.Column("out_bytes", sa.Integer, nullable=True),
        sa.Column("src_mtime", sa.Float, nullable=True),
        sa.Column("fps", sa.Float, nullable=True),
        sa.Column("progress", sa.Float, nullable=True),
        sa.Column("eta_seconds", sa.Float, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("batch", sa.String(32), nullable=True),
        sa.Column("change_id", sa.Integer, nullable=True),
        sa.Column("op_id", sa.Integer, nullable=True),
    )
    op.create_index("ix_compress_jobs_candidate_id", "compress_jobs", ["candidate_id"])
    op.create_index("ix_compress_jobs_path", "compress_jobs", ["path"])
    op.create_index("ix_compress_jobs_status", "compress_jobs", ["status"])
    op.create_index("ix_compress_jobs_batch", "compress_jobs", ["batch"])
    op.create_table(
        "compress_candidates",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("path", sa.Text, nullable=False, unique=True),
        sa.Column("root_id", sa.Integer, nullable=True),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("mtime", sa.Float, nullable=False),
        sa.Column("container", sa.String(32), nullable=True),
        sa.Column("codec", sa.String(32), nullable=True),
        sa.Column("pix_fmt", sa.String(32), nullable=True),
        sa.Column("width", sa.Integer, nullable=True),
        sa.Column("height", sa.Integer, nullable=True),
        sa.Column("duration", sa.Float, nullable=True),
        sa.Column("bitrate", sa.Integer, nullable=True),
        sa.Column("video_bytes", sa.Integer, nullable=True),
        sa.Column("facts", sa.Text, nullable=True),
        sa.Column("verdict", sa.String(12), nullable=False),
        sa.Column("state", sa.String(14), nullable=False),
        sa.Column("reason_code", sa.String(20), nullable=True),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("out_ext", sa.String(8), nullable=True),
        sa.Column("last_status", sa.String(14), nullable=True),
        sa.Column("last_size", sa.Integer, nullable=True),
        sa.Column("last_mtime", sa.Float, nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        sa.Column("test", sa.Text, nullable=True),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("gone", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_compress_candidates_kind", "compress_candidates", ["kind"])
    op.create_index("ix_compress_candidates_verdict", "compress_candidates", ["verdict"])
    op.create_index("ix_compress_candidates_kind_state", "compress_candidates", ["kind", "state", "gone"])
    with op.batch_alter_table("journal_op") as b:
        b.add_column(sa.Column("unit", sa.Integer, nullable=True))
        b.create_index("ix_journal_op_unit", ["unit"])


def downgrade() -> None:
    with op.batch_alter_table("journal_op") as b:
        b.drop_index("ix_journal_op_unit")
        b.drop_column("unit")
    op.drop_index("ix_compress_candidates_kind_state", "compress_candidates")
    op.drop_index("ix_compress_candidates_verdict", "compress_candidates")
    op.drop_index("ix_compress_candidates_kind", "compress_candidates")
    op.drop_table("compress_candidates")
    for ix in ("batch", "status", "path", "candidate_id"):
        op.drop_index(f"ix_compress_jobs_{ix}", "compress_jobs")
    op.drop_table("compress_jobs")
