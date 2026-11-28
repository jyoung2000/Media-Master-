"""Phase 3: library roots, identity, series groups, review, match rules, plans, journal, jobs

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE library_root (
	id INTEGER NOT NULL, 
	category VARCHAR(10) NOT NULL, 
	path TEXT NOT NULL, 
	organize_in_place BOOLEAN NOT NULL, 
	deletions_allowed BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (path)
)""")
    op.execute("""CREATE INDEX ix_library_root_category ON library_root (category)""")
    op.execute("""CREATE TABLE identity (
	id INTEGER NOT NULL, 
	category VARCHAR(10) NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	ext_id VARCHAR(64) NOT NULL, 
	title TEXT NOT NULL, 
	original_title TEXT, 
	year INTEGER, 
	runtime_minutes INTEGER, 
	external_ids TEXT NOT NULL, 
	episodes_loaded BOOLEAN NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
)""")
    op.execute("""CREATE UNIQUE INDEX ux_identity_source_ext ON identity (source, ext_id)""")
    op.execute("""CREATE TABLE episode_ref (
	id INTEGER NOT NULL, 
	identity_id INTEGER NOT NULL, 
	season INTEGER, 
	episode INTEGER, 
	absolute INTEGER, 
	title TEXT, 
	air_date VARCHAR(10), 
	runtime_minutes INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(identity_id) REFERENCES identity (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE INDEX ix_episode_ref_identity ON episode_ref (identity_id, season, episode)""")
    op.execute("""CREATE TABLE series_group (
	id INTEGER NOT NULL, 
	"key" TEXT NOT NULL, 
	memo_key TEXT NOT NULL, 
	category VARCHAR(10) NOT NULL, 
	title TEXT, 
	year INTEGER, 
	folder TEXT NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	identity_id INTEGER, 
	score INTEGER, 
	method VARCHAR(16), 
	decided_by VARCHAR(8), 
	reason TEXT, 
	candidates TEXT NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE ("key"), 
	FOREIGN KEY(identity_id) REFERENCES identity (id) ON DELETE SET NULL
)""")
    op.execute("""CREATE INDEX ix_series_group_memo_key ON series_group (memo_key)""")
    op.execute("""CREATE TABLE "match" (
	media_file_id INTEGER NOT NULL, 
	identity_id INTEGER NOT NULL, 
	season INTEGER, 
	episodes TEXT NOT NULL, 
	episode_title TEXT, 
	score INTEGER NOT NULL, 
	method VARCHAR(16) NOT NULL, 
	decided_by VARCHAR(8) NOT NULL, 
	note TEXT, 
	PRIMARY KEY (media_file_id), 
	FOREIGN KEY(media_file_id) REFERENCES media_file (id) ON DELETE CASCADE, 
	FOREIGN KEY(identity_id) REFERENCES identity (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE INDEX ix_match_identity_id ON "match" (identity_id)""")
    op.execute("""CREATE TABLE review_item (
	id INTEGER NOT NULL, 
	series_group_id INTEGER NOT NULL, 
	reason TEXT NOT NULL, 
	status VARCHAR(10) NOT NULL, 
	created_at DATETIME NOT NULL, 
	resolved_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (series_group_id), 
	FOREIGN KEY(series_group_id) REFERENCES series_group (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE match_rule (
	id INTEGER NOT NULL, 
	pattern TEXT NOT NULL, 
	category VARCHAR(10) NOT NULL, 
	identity_id INTEGER, 
	action VARCHAR(10) NOT NULL, 
	pinned BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(identity_id) REFERENCES identity (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE "plan" (
	id INTEGER NOT NULL, 
	media_file_id INTEGER NOT NULL, 
	action VARCHAR(10) NOT NULL, 
	src TEXT NOT NULL, 
	dst TEXT NOT NULL, 
	sidecars TEXT NOT NULL, 
	status VARCHAR(10) NOT NULL, 
	reason TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (media_file_id), 
	FOREIGN KEY(media_file_id) REFERENCES media_file (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE journal_op (
	id INTEGER NOT NULL, 
	batch VARCHAR(32) NOT NULL, 
	media_file_id INTEGER, 
	op VARCHAR(10) NOT NULL, 
	src TEXT NOT NULL, 
	dst TEXT NOT NULL, 
	size INTEGER, 
	mtime FLOAT, 
	status VARCHAR(10) NOT NULL, 
	error TEXT, 
	created_at DATETIME NOT NULL, 
	undone_at DATETIME, 
	PRIMARY KEY (id), 
	FOREIGN KEY(media_file_id) REFERENCES media_file (id) ON DELETE SET NULL
)""")
    op.execute("""CREATE INDEX ix_journal_op_batch ON journal_op (batch)""")
    op.execute("""CREATE INDEX ix_journal_op_media_file_id ON journal_op (media_file_id)""")
    op.execute("""CREATE INDEX ix_journal_op_created_at ON journal_op (created_at)""")
    op.execute("""CREATE TABLE job (
	id INTEGER NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	status VARCHAR(10) NOT NULL, 
	detail TEXT, 
	created_at DATETIME NOT NULL, 
	finished_at DATETIME, 
	PRIMARY KEY (id)
)""")
    op.execute("""CREATE INDEX ix_job_created_at ON job (created_at)""")
    op.create_index("ix_plan_dst", "plan", ["dst"])
    with op.batch_alter_table("watch_rule") as b:
        b.add_column(sa.Column("library_id", sa.Integer(), nullable=True))
        b.create_index("ix_watch_rule_library_id", ["library_id"])
    with op.batch_alter_table("media_file") as b:
        b.add_column(sa.Column("group_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("media_info", sa.Text(), nullable=True))
        b.add_column(sa.Column("probe_key", sa.String(80), nullable=True))
        b.add_column(sa.Column("duplicate_of", sa.Integer(), nullable=True))
        b.create_index("ix_media_file_group_id", ["group_id"])


def downgrade() -> None:
    with op.batch_alter_table("media_file") as b:
        b.drop_index("ix_media_file_group_id")
        for c in ("duplicate_of", "probe_key", "media_info", "group_id"):
            b.drop_column(c)
    with op.batch_alter_table("watch_rule") as b:
        b.drop_index("ix_watch_rule_library_id")
        b.drop_column("library_id")
    op.drop_table("job")
    op.drop_table("journal_op")
    op.drop_table("plan")
    op.drop_table("match_rule")
    op.drop_table("review_item")
    op.drop_table("match")
    op.drop_table("series_group")
    op.drop_table("episode_ref")
    op.drop_table("identity")
    op.drop_table("library_root")
