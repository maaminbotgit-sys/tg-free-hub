"""Full, persistent conversation history with the bot (separate from the short AI context window)."""
import json
import time

from .db import DB


def log(db: DB, user_id: int, role: str, content: str, provider: str = "", model: str = "",
        tokens: int = 0, cost: float = 0.0) -> None:
    db.x("INSERT INTO chat_log(user_id,role,content,ts,provider,model,tokens,cost) VALUES(?,?,?,?,?,?,?,?)",
         (user_id, role, content, time.time(), provider, model, tokens, cost), mark_dirty=False)


def messages(db: DB, user_id: int, limit: int = 20, before_id: int = 0, q: str = "") -> list[dict]:
    sql, args = "SELECT * FROM chat_log WHERE user_id=?", [user_id]
    if before_id:
        sql += " AND id<?"
        args.append(before_id)
    if q:
        sql += " AND content LIKE ?"
        args.append(f"%{q}%")
    rows = db.q(sql + " ORDER BY id DESC LIMIT ?", tuple(args + [min(max(limit, 1), 500)]))
    return [dict(r) for r in reversed(rows)]


def users(db: DB, limit: int = 20) -> list[dict]:
    rows = db.q("SELECT user_id, COUNT(*) AS n, MAX(ts) AS last_ts, COALESCE(SUM(tokens),0) AS tokens, "
                "COALESCE(SUM(cost),0) AS cost FROM chat_log GROUP BY user_id ORDER BY last_ts DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


def count(db: DB, user_id: int | None = None) -> int:
    if user_id is None:
        return db.one("SELECT COUNT(*) c FROM chat_log")["c"]
    return db.one("SELECT COUNT(*) c FROM chat_log WHERE user_id=?", (user_id,))["c"]


def forget(db: DB, user_id: int) -> int:
    n = count(db, user_id)
    db.x("DELETE FROM chat_log WHERE user_id=?", (user_id,), mark_dirty=False)
    db.x("DELETE FROM chat_history WHERE user_id=?", (user_id,), mark_dirty=False)
    return n


def export_json(db: DB, user_id: int) -> bytes:
    rows = [dict(r) for r in db.q("SELECT ts, role, content, provider, model FROM chat_log WHERE user_id=? ORDER BY id",
                                  (user_id,))]
    for r in rows:
        r["time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.pop("ts")))
    return json.dumps(rows, ensure_ascii=False, indent=1).encode()


def render(rows: list[dict], width: int = 300) -> str:
    out = []
    for r in rows:
        who = "👤" if r["role"] == "user" else "🤖"
        when = time.strftime("%d/%m %H:%M", time.localtime(r["ts"]))
        text = r["content"].replace("\n", " ")
        out.append(f"{who} {when}  {text[:width]}{'…' if len(text) > width else ''}")
    return "\n".join(out) or "אין הודעות."
