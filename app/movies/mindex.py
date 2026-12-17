"""2.34.0 phone_catalog (section 16): a compact copy of the catalog for the phone.

GET /api/movies/index?since=<t>&epoch=<e> -> only what changed since t (gzip on the way), or everything when the epoch
changed (a restriction, a hidden genre or a category changed what this viewer may see). The phone keeps it in IndexedDB
and searches, filters and combines genres by itself: at once, and also without a network.

What the viewer must not see is never in it (20.6): the same rvis() filter as every other path."""
from __future__ import annotations

import gzip
import json
import time

from . import genres as G

SCHEMA = """
CREATE TABLE IF NOT EXISTS movie_index_gone(movie_id INTEGER PRIMARY KEY, ts REAL NOT NULL);
CREATE TRIGGER IF NOT EXISTS mv_idx_ins AFTER INSERT ON movies BEGIN
  UPDATE movies SET changed=(julianday('now') - 2440587.5) * 86400.0 WHERE id=new.id;
END;
CREATE TRIGGER IF NOT EXISTS mv_idx_upd AFTER UPDATE OF title, title_en, orig_title, year, rating, poster, hidden, quality,
  n_sources, type, region, rflags ON movies BEGIN
  UPDATE movies SET changed=(julianday('now') - 2440587.5) * 86400.0 WHERE id=new.id;
END;
CREATE TRIGGER IF NOT EXISTS mv_idx_del AFTER DELETE ON movies BEGIN
  INSERT OR REPLACE INTO movie_index_gone(movie_id, ts) VALUES(old.id, (julianday('now') - 2440587.5) * 86400.0);
END;
CREATE TRIGGER IF NOT EXISTS mv_idx_g_ins AFTER INSERT ON movie_genres BEGIN
  UPDATE movies SET changed=(julianday('now') - 2440587.5) * 86400.0 WHERE id=new.movie_id;
END;
CREATE TRIGGER IF NOT EXISTS mv_idx_g_del AFTER DELETE ON movie_genres BEGIN
  UPDATE movies SET changed=(julianday('now') - 2440587.5) * 86400.0 WHERE id=old.movie_id;
END;
"""
FIELDS = ["id", "type", "title", "title_en", "year", "rating", "genres", "poster", "quality", "added", "count"]


class MovieIndex:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(movies)").fetchall()}
            if "changed" not in cols:
                self.db.conn.execute("ALTER TABLE movies ADD COLUMN changed REAL NOT NULL DEFAULT 0")
                self.db.conn.execute("CREATE INDEX IF NOT EXISTS idx_movies_changed ON movies(changed)")
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()

    def epoch(self) -> str:
        rs = getattr(self.hub, "restrict", None)
        return f"{self.db.meta_get('mindex_epoch', '1') or '1'}.{getattr(rs, '_rev', 0)}"

    def bump(self) -> None:
        self.db.meta_set("mindex_epoch", str(int(self.db.meta_get("mindex_epoch", "1") or 1) + 1))

    def build(self, since: float = 0, epoch: str = "") -> dict:
        """For the viewer bound by restrict.set_viewer. A different epoch -> everything again."""
        from .tmdb import img
        now = time.time()
        full = not since or epoch != self.epoch()
        since = 0 if full else float(since) - 2            # a little overlap (clocks, a write in the same second)
        rows = self.db.q("SELECT id, type, title, title_en, year, rating, poster, quality, added, n_sources, hidden, rvis(id) v "
                         "FROM movies WHERE changed>=?" if not full else
                         "SELECT id, type, title, title_en, year, rating, poster, quality, added, n_sources, hidden, rvis(id) v "
                         "FROM movies WHERE hidden=0", (since,) if not full else ())
        rs = getattr(self.hub, "restrict", None)
        hg = rs.hidden_genres() if rs is not None else set()
        ids = [r["id"] for r in rows if r["v"] and not r["hidden"]]
        gm: dict[int, list[int]] = {}
        for i in range(0, len(ids), 800):
            part = ids[i:i + 800]
            for g in self.db.q(f"SELECT movie_id, genre FROM movie_genres WHERE movie_id IN ({','.join('?' * len(part))})", tuple(part)):
                if g["genre"] not in hg and G.name(g["genre"]):
                    gm.setdefault(g["movie_id"], []).append(g["genre"])
        items, gone = [], []
        for r in rows:
            if not r["v"] or r["hidden"]:
                gone.append(r["id"])                       # hidden now, or not for this viewer: off the phone
                continue
            items.append([r["id"], r["type"][0], r["title"], r["title_en"] if r["title_en"] != r["title"] else "", r["year"],
                          round(r["rating"] or 0, 1), gm.get(r["id"], []), img(r["poster"], "w185"), r["quality"],
                          int(r["added"] or 0), r["n_sources"]])
        if not full:
            gone += [r["movie_id"] for r in self.db.q("SELECT movie_id FROM movie_index_gone WHERE ts>=?", (since,))]
        names = {g: G.name(g) for g in {x for it in items for x in it[6]}}
        return {"t": now, "epoch": self.epoch(), "full": full, "fields": FIELDS, "items": items, "gone": sorted(set(gone)),
                "genres": names}

    @staticmethod
    def pack(data: dict) -> bytes:
        return gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)
