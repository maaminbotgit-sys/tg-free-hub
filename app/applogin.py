"""Signing in to the movies / music pages outside Telegram (the Android app, a phone browser).

The page asks for a code, opens t.me/<bot>?start=applogin_<code>, the user taps "yes, it's me" in the bot, and the
page (which polls) receives a long-lived token. Codes live 10 minutes and are used once."""
import secrets
import time

from .security import make_token

TTL = 600
TOKEN_TTL = 180 * 86400
MAX_PENDING = 300


class LoginError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def new_code(db) -> str:
    now = time.time()
    db.x("DELETE FROM app_logins WHERE created<?", (now - 900,), mark_dirty=False)
    if db.one("SELECT COUNT(*) c FROM app_logins WHERE status='pending'")["c"] > MAX_PENDING:
        raise LoginError(429, "יותר מדי בקשות כניסה. נסו שוב בעוד כמה דקות.")
    code = secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")
    db.x("INSERT INTO app_logins(code,user_id,status,created) VALUES(?,0,'pending',?)", (code, now), mark_dirty=False)
    return code


def pending(db, code: str):
    row = db.one("SELECT * FROM app_logins WHERE code=?", ((code or "")[:40],))
    if not row or row["status"] != "pending" or row["created"] < time.time() - TTL:
        return None
    return row


def answer(db, code: str, uid: int, ok: bool) -> bool:
    if not pending(db, code):
        return False
    if ok:
        db.x("UPDATE app_logins SET status='ok', user_id=? WHERE code=?", (uid, code), mark_dirty=False)
    else:
        db.x("UPDATE app_logins SET status='denied' WHERE code=?", (code,), mark_dirty=False)
    return True


def poll(db, code: str, secret: str, is_allowed) -> dict:
    row = db.one("SELECT * FROM app_logins WHERE code=?", ((code or "")[:40],))
    if not row or row["created"] < time.time() - TTL or row["status"] == "used":
        raise LoginError(404, "הבקשה פגה. התחילו כניסה מחדש.")
    if row["status"] == "denied":
        return {"status": "denied"}
    if row["status"] != "ok" or not is_allowed(row["user_id"]):
        return {"status": "pending"}
    db.x("UPDATE app_logins SET status='used' WHERE code=?", (row["code"],), mark_dirty=False)
    return {"status": "ok", "token": make_token(secret, row["user_id"], TOKEN_TTL), "user_id": row["user_id"]}
