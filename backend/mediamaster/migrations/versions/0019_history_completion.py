"""Index the completion times used by History's seven-day rollback filter."""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_change_set_finished_at", "change_set", ["finished_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_change_set_finished_at", table_name="change_set", if_exists=True)
