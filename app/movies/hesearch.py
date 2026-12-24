"""2.39.0 (section ז.2): search in Hebrew that forgives how a name is written.

A second full-text index, movies_nfts, holds every title NORMALIZED: no niqqud, no geresh / gershayim / quotes, final
letters as regular ones (ם->מ ...), and the vowel letters ו / י inside a word dropped, so full and defective spelling
(כתיב מלא / חסר: "שומר" / "שמר", "דיג'יי" / "דיג׳י") meet. The query is normalized the same way; every word is a prefix
("bm25" ranks). No LIKE on the big tables.
The index is kept up to date by plain SQL triggers that only remember WHICH titles changed (movies_nfts_dirty); the
normalizing itself is Python (sync(), before a search and after a build), so the database never needs a Python
function to be written to (sqlite3 on the server keeps working on it).
"""
from __future__ import annotations

import re

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS movies_nfts USING fts5(t, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS movies_nfts_dirty(id INTEGER PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS movies_nfts_ai AFTER INSERT ON movies BEGIN
  INSERT OR IGNORE INTO movies_nfts_dirty(id) VALUES (new.id);
END;
CREATE TRIGGER IF NOT EXISTS movies_nfts_au AFTER UPDATE OF title, title_en, orig_title ON movies BEGIN
  INSERT OR IGNORE INTO movies_nfts_dirty(id) VALUES (new.id);
END;
CREATE TRIGGER IF NOT EXISTS movies_nfts_ad AFTER DELETE ON movies BEGIN
  INSERT OR IGNORE INTO movies_nfts_dirty(id) VALUES (old.id);
END;
"""
NIQQUD = re.compile(r"[\u0591-\u05C7]")
QUOTES = re.compile(r"[׳״'\"`’‘]")
FINALS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})
HEB = re.compile(r"[\u05D0-\u05EA]")
META = "nfts:built"


def norm_word(w: str) -> str:
    if not HEB.search(w):
        return w
    w = w.translate(FINALS)
    if len(w) > 2:                                   # full / defective spelling: ו and י inside the word go
        w = w[0] + re.sub(r"[וי]", "", w[1:-1]) + w[-1]
        w = w[0] + w[1:].replace("וו", "ו").replace("יי", "י")
    return w


def norm(text: str) -> str:
    t = NIQQUD.sub("", (text or "").lower())
    t = QUOTES.sub("", t)
    t = re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)
    return " ".join(norm_word(w) for w in t.split())


def ensure(db) -> None:
    with db._lock:
        db.conn.executescript(SCHEMA)
        db.conn.commit()
    if not db.meta_get(META, ""):                    # once: every title is dirty
        with db._lock:
            db.conn.execute("INSERT OR IGNORE INTO movies_nfts_dirty(id) SELECT id FROM movies")
            db.conn.commit()
        db.meta_set(META, "1")


def sync(db, limit: int = 50000) -> int:
    rows = db.q("SELECT id FROM movies_nfts_dirty LIMIT ?", (limit,))
    if not rows:
        return 0
    ids = [r["id"] for r in rows]
    for i in range(0, len(ids), 500):                # the lock per 500 titles: the bot never waits long
        with db._lock:
            cur = db.conn.cursor()
            part = ids[i:i + 500]
            marks = ",".join("?" * len(part))
            have = {r[0]: r for r in cur.execute(f"SELECT id, title, title_en, orig_title FROM movies WHERE id IN ({marks})", part)}
            cur.execute(f"DELETE FROM movies_nfts WHERE rowid IN ({marks})", part)
            cur.executemany("INSERT INTO movies_nfts(rowid, t) VALUES(?,?)",
                            [(mid, norm(" ".join(x for x in r[1:] if x))) for mid, r in have.items()])
            cur.execute(f"DELETE FROM movies_nfts_dirty WHERE id IN ({marks})", part)
            db.conn.commit()
    return len(ids)


def match(q: str) -> str:
    """The FTS query: every normalized word as a prefix ("שמר"*)."""
    toks = [t for t in norm(q).split() if t][:6]
    return " ".join(f'"{t}"*' for t in toks)


def has_hebrew(q: str) -> bool:
    return bool(HEB.search(q or ""))
