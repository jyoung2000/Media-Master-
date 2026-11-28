"""Phase 4: offline anime tables (SPEC §5.5): dataset entries, title index, season mapping

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28

Filled at runtime from datasets downloaded into /config (never committed). Plain tables
without ORM models: they are rebuilt wholesale by mediamaster.anime.datasets.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE anime_entry (
	id INTEGER NOT NULL,
	anidb INTEGER,
	anilist INTEGER,
	mal INTEGER,
	kitsu INTEGER,
	title TEXT NOT NULL,
	type VARCHAR(10) NOT NULL,
	episodes INTEGER,
	status VARCHAR(10),
	year INTEGER,
	season VARCHAR(10),
	duration_s INTEGER,
	PRIMARY KEY (id)
)""")
    for col in ("anidb", "anilist", "mal", "kitsu"):
        op.execute(f"CREATE INDEX ix_anime_entry_{col} ON anime_entry ({col})")
    op.execute("""CREATE TABLE anime_title (
	key TEXT NOT NULL,
	entry_id INTEGER NOT NULL,
	is_main BOOLEAN NOT NULL
)""")
    op.execute("CREATE INDEX ix_anime_title_key ON anime_title (key)")
    op.execute("CREATE INDEX ix_anime_title_entry ON anime_title (entry_id)")
    op.execute("""CREATE TABLE anime_map (
	anidb INTEGER NOT NULL,
	name TEXT,
	tvdb INTEGER,
	tvdb_season VARCHAR(4),
	tvdb_offset INTEGER,
	tmdb_tv INTEGER,
	tmdb_season VARCHAR(4),
	tmdb_offset INTEGER,
	tmdb_movie TEXT,
	imdb TEXT,
	mappings TEXT NOT NULL,
	PRIMARY KEY (anidb)
)""")
    op.execute("CREATE INDEX ix_anime_map_tvdb ON anime_map (tvdb)")
    op.execute("CREATE INDEX ix_anime_map_tmdb_tv ON anime_map (tmdb_tv)")


def downgrade() -> None:
    op.execute("DROP TABLE anime_map")
    op.execute("DROP TABLE anime_title")
    op.execute("DROP TABLE anime_entry")
