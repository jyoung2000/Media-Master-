"""Phase 6: identity certification and collection for routing rules (SPEC §6.3)

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("identity", sa.Column("certification", sa.String(16), nullable=True))
    op.add_column("identity", sa.Column("collection", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("identity", "collection")
    op.drop_column("identity", "certification")
