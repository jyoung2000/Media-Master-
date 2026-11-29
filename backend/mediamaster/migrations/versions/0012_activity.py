"""Phase 10 part 2: the activity model (job, job_item) and the live folder totals (size_total).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-29

`job` is widened (kind String(24), status String(12)) and gains the columns of plan §3.1. Its
existing rows keep their values and take the defaults. `job_item` holds the plan a job runs,
one row per item, and `size_total` the running totals of plan §4. This migration walks no
folder: `size_total` starts empty and fills in at the next scan of each folder ("Not checked
yet" until then).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_NEW_JOB_COLUMNS = (
    ("title", sa.Text(), None),
    ("who", sa.String(12), None),
    ("phase", sa.String(24), None),
    ("params", sa.Text(), None),
    ("result", sa.Text(), None),
    ("reason", sa.Text(), None),
    ("current_path", sa.Text(), None),
    ("total_items", sa.Integer(), "0"),
    ("done_items", sa.Integer(), "0"),
    ("total_bytes", sa.Integer(), "0"),
    ("done_bytes", sa.Integer(), "0"),
    ("pos_bytes", sa.Integer(), "0"),
    ("total_known", sa.Boolean(), "0"),
    ("seen_items", sa.Integer(), "0"),
    ("rate_bps", sa.Float(), None),
    ("eta_seconds", sa.Integer(), None),
    ("change_batch", sa.String(32), None),
    ("queue_pos", sa.Integer(), None),
    ("can_pause", sa.Boolean(), "0"),
    ("can_stop", sa.Boolean(), "0"),
    ("seq", sa.Integer(), "0"),
    ("started_at", sa.DateTime(timezone=True), None),
    ("updated_at", sa.DateTime(timezone=True), None),
)


def upgrade() -> None:
    with op.batch_alter_table("job") as batch:
        batch.alter_column("kind", existing_type=sa.String(16), type_=sa.String(24), existing_nullable=False)
        batch.alter_column("status", existing_type=sa.String(10), type_=sa.String(12), existing_nullable=False)
        for name, typ, default in _NEW_JOB_COLUMNS:
            batch.add_column(sa.Column(name, typ, nullable=True,
                                       server_default=None if default is None else sa.text(default)))
    op.create_table(
        "job_item",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("job_id", sa.Integer, sa.ForeignKey("job.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("media_file_id", sa.Integer, nullable=True),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("size", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("state", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("outcome", sa.String(24), nullable=True),
        sa.Column("step_token", sa.String(64), nullable=True),
        sa.Column("bytes_done", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("job_id", "seq", name="uq_job_item_seq"),
    )
    op.create_index("ix_job_item_job_state", "job_item", ["job_id", "state"])
    op.create_table(
        "size_total",
        sa.Column("scope", sa.String(12), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("files", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("bytes", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("other_files", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("other_bytes", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("scope", "key", name="pk_size_total"),
    )


def downgrade() -> None:
    op.drop_table("size_total")
    op.drop_index("ix_job_item_job_state", table_name="job_item")
    op.drop_table("job_item")
    with op.batch_alter_table("job") as batch:
        for name, _typ, _default in reversed(_NEW_JOB_COLUMNS):
            batch.drop_column(name)
        batch.alter_column("status", existing_type=sa.String(12), type_=sa.String(10), existing_nullable=False)
        batch.alter_column("kind", existing_type=sa.String(24), type_=sa.String(16), existing_nullable=False)
