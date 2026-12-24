"""Persistence for scanned group history (SQLite, searchable with FTS5)."""
import csv
import io
import json
import re
import time

from ..db import DB
from .history import GroupMessage


def upsert_group(db: DB, chat_id: int, title: str = "", username: str = "") -> None:
    db.x("INSERT INTO tg_groups(chat_id,title,username) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
         "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE title END, "
         "username=CASE WHEN excluded.username!='' THEN excluded.username ELSE username END",
         (chat_id, title, username))


def last_id(db: DB, chat_id: int) -> int:
    r = db.one("SELECT last_id FROM tg_groups WHERE chat_id=?", (chat_id,))
    return r["last_id"] if r else 0


def insert_batch(db: DB, chat_id: int, batch: list[GroupMessage]) -> int:
    """Returns how many rows were actually new. Idempotent (INSERT OR IGNORE)."""
    if not batch:
        return 0
    before = db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=?", (chat_id,))["c"]
    with db._lock:
        db.conn.executemany(
            "INSERT OR IGNORE INTO tg_messages(chat_id,msg_id,ts,date,sender_id,sender_name,text,reply_to,kind,"
            "file_name,size,mime,duration,doc_id,grouped_id,width,height) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(chat_id, m.id, m.ts, m.date, m.sender_id, m.sender_name, m.text, m.reply_to, m.kind,
              m.file_name, m.size, m.mime, m.duration, m.doc_id, m.grouped_id, m.width, m.height) for m in batch])
        db.conn.commit()
    after = db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=?", (chat_id,))["c"]
    top = max(m.id for m in batch)
    db.x("UPDATE tg_groups SET last_id=MAX(last_id, ?), total=?, synced_at=?, "
         "first_ts=CASE WHEN first_ts=0 OR ? < first_ts THEN ? ELSE first_ts END, last_ts=MAX(last_ts, ?) WHERE chat_id=?",
         (top, after, time.time(), min(m.ts for m in batch), min(m.ts for m in batch), max(m.ts for m in batch), chat_id))
    return after - before


def upsert_media(db: DB, chat_id: int, batch: list[GroupMessage], count: bool = True) -> int:
    """Media scan: add missing media messages and fill in file details of ones saved before details were kept.
    Returns how many rows changed. Does not touch the group's resume point (last_id).
    count=False (2.39.0): the group's total is counted once at the end (recount), not after every batch.
    db.media_updated counts rows whose details changed (only those need the catalog read again from the start)."""
    if not batch:
        return 0
    with db._lock:
        cur = db.conn.executemany(
            "INSERT OR IGNORE INTO tg_messages(chat_id,msg_id,ts,date,sender_id,sender_name,text,reply_to,kind,"
            "file_name,size,mime,duration,doc_id,grouped_id,width,height) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(chat_id, m.id, m.ts, m.date, m.sender_id, m.sender_name, m.text, m.reply_to, m.kind,
              m.file_name, m.size, m.mime, m.duration, m.doc_id, m.grouped_id, m.width, m.height) for m in batch])
        added = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        cur = db.conn.executemany(
            "UPDATE tg_messages SET file_name=?, size=?, mime=?, duration=?, kind=?, doc_id=?, grouped_id=?, width=?, height=? "
            "WHERE chat_id=? AND msg_id=? AND (file_name!=? OR size!=? OR mime!=? OR duration!=? OR doc_id!=? OR width!=?)",
            [(m.file_name, m.size, m.mime, m.duration, m.kind, m.doc_id, m.grouped_id, m.width, m.height, chat_id, m.id,
              m.file_name, m.size, m.mime, m.duration, m.doc_id, m.width) for m in batch])
        changed = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        db.conn.commit()
        if changed:
            db.media_updated = getattr(db, "media_updated", 0) + changed
    if added and count:
        recount(db, chat_id)
    return added + changed


def recount(db: DB, chat_id: int) -> None:
    n = db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=?", (chat_id,))["c"]
    db.x("UPDATE tg_groups SET total=? WHERE chat_id=?", (n, chat_id))


def mark_complete(db: DB, chat_id: int) -> None:
    db.x("UPDATE tg_groups SET complete=1, synced_at=? WHERE chat_id=?", (time.time(), chat_id))


def groups(db: DB) -> list[dict]:
    return [dict(r) for r in db.q("SELECT * FROM tg_groups ORDER BY synced_at DESC")]


def group(db: DB, chat_id: int) -> dict | None:
    r = db.one("SELECT * FROM tg_groups WHERE chat_id=?", (chat_id,))
    return dict(r) if r else None


def messages(db: DB, chat_id: int, after_id: int = 0, limit: int = 100, q: str = "") -> list[dict]:
    limit = min(max(limit, 1), 1000)
    if q:
        match = _fts(q)
        if not match:
            return []
        rows = db.q("SELECT m.* FROM tg_messages_fts f JOIN tg_messages m ON m.rowid=f.rowid "
                    "WHERE tg_messages_fts MATCH ? AND m.chat_id=? AND m.msg_id>? ORDER BY m.msg_id LIMIT ?",
                    (match, chat_id, after_id, limit))
    else:
        rows = db.q("SELECT * FROM tg_messages WHERE chat_id=? AND msg_id>? ORDER BY msg_id LIMIT ?",
                    (chat_id, after_id, limit))
    return [dict(r) for r in rows]


def _fts(q: str) -> str:
    return " ".join(f'"{t}"*' for t in re.findall(r"\w+", q, re.UNICODE)[:8])


def search_all(db: DB, q: str, limit: int = 15) -> list[dict]:
    match = _fts(q)
    if not match:
        return []
    rows = db.q("SELECT m.*, g.title FROM tg_messages_fts f JOIN tg_messages m ON m.rowid=f.rowid "
                "LEFT JOIN tg_groups g ON g.chat_id=m.chat_id WHERE tg_messages_fts MATCH ? "
                "ORDER BY bm25(tg_messages_fts) LIMIT ?", (match, limit))
    return [dict(r) for r in rows]


def top_senders(db: DB, chat_id: int, limit: int = 8) -> list[dict]:
    return [dict(r) for r in db.q(
        "SELECT sender_id, MAX(sender_name) AS name, COUNT(*) AS n FROM tg_messages WHERE chat_id=? "
        "GROUP BY sender_id ORDER BY n DESC LIMIT ?", (chat_id, limit))]


def forget(db: DB, chat_id: int) -> int:
    n = db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=?", (chat_id,))["c"]
    db.x("DELETE FROM tg_messages WHERE chat_id=?", (chat_id,))
    db.x("DELETE FROM tg_groups WHERE chat_id=?", (chat_id,))
    return n


def export(db: DB, chat_id: int, fmt: str = "json") -> tuple[str, bytes]:
    rows = [dict(r) for r in db.q("SELECT msg_id,date,sender_id,sender_name,text,reply_to,kind FROM tg_messages "
                                  "WHERE chat_id=? ORDER BY msg_id", (chat_id,))]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["msg_id", "date", "sender_id", "sender_name", "text", "reply_to", "kind"])
        w.writeheader()
        w.writerows(rows)
        return f"group_{abs(chat_id)}.csv", ("\ufeff" + buf.getvalue()).encode("utf-8")   # BOM: Excel reads Hebrew
    return f"group_{abs(chat_id)}.json", json.dumps(rows, ensure_ascii=False).encode()
