"""Index media_file.parent_id.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-07

Planning a file looks up its sidecars by `parent_id`. Without an index each lookup scanned the
whole media_file table (68,000 rows on the owner's library: about 100 ms), once per planned file,
so a planning pass kept a CPU busy for minutes and slowed every page. No row changes.
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_media_file_parent_id", "media_file", ["parent_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_media_file_parent_id", table_name="media_file", if_exists=True)
