"""Phase 9: compress_jobs.quality (the measured picture check)

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-29

Jalon's request of 2026-11-29T17:35Z ("Ensure compression doesnt lose fps or video quality"):
every video job is compared with its original frame by frame (SSIM, PSNR, VMAF when ffmpeg
has libvmaf) before the swap; the scores are kept on the job as JSON and shown in
GET /compress/jobs. Null for jobs from before this revision and for images. No backfill.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("compress_jobs") as batch:
        batch.add_column(sa.Column("quality", sa.Text, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("compress_jobs") as batch:
        batch.drop_column("quality")
