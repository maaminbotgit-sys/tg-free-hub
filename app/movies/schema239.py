"""2.39.0: new columns and tables of the catalog (added in place to databases that already run)."""
from __future__ import annotations

SCHEMA = """
CREATE TABLE IF NOT EXISTS tmdb_neg(           -- (b) titles TMDB did not find: not asked again for a while
  key TEXT PRIMARY KEY,
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tg_file_ids(         -- (c, h) pictures already uploaded once: sent again by file_id
  key TEXT PRIMARY KEY,
  file_id TEXT NOT NULL,
  at REAL NOT NULL
);
"""

COLUMNS = (
    ("tmdb_genre_ids", "TEXT NOT NULL DEFAULT ''"), # (a) TMDB's raw genre ids, JSON
    ("logo", "TEXT NOT NULL DEFAULT ''"),           # (c) TMDB logo path (Hebrew, English, no language)
    ("countries", "TEXT NOT NULL DEFAULT ''"),      # (h) ISO codes, JSON
    ("kw_ids", "TEXT NOT NULL DEFAULT ''"),         # (ט) TMDB keyword ids, JSON
    ("banner_src", "TEXT NOT NULL DEFAULT ''"),     # (h) tmdb_logo | group_photo | group_thumb | text
    ("details_at", "REAL NOT NULL DEFAULT 0"),      # one details call per title (append_to_response)
)


def ensure(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        have = {r[1] for r in db.conn.execute("PRAGMA table_info(movies)")}
        for col, ddl in COLUMNS:
            if col not in have:
                db.conn.execute(f"ALTER TABLE movies ADD COLUMN {col} {ddl}")
        # hot queries (EXPLAIN QUERY PLAN, section b.6): what is still waiting for TMDB, posts by title, sources by chat
        db.conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_enriched ON movies(enriched, hidden, added)")
        db.conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_tmdb ON movies(tmdb_id, type)")
        db.conn.commit()
