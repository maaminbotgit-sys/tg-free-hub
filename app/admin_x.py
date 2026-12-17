"""Wave 7, part B (2.18.0): the admin panel. Every idea is behind its own switch.

Users and access:  users_panel, user_block, per_feature_permission, personal_quota, roles, device_sessions, login_attempts, audit_log
Operations:        live_dashboard, health_check_page, live_log, restart_button, version_rollback_ui, daily_auto_backup,
                   restore_from_panel, settings_import_export, feature_presets, db_browser
Content:           catalog_editor, review_lists, music_library_panel, stores_panel, broadcast, broadcast_templates,
                   announcement_banner, branding, edit_all_texts, admin_notify_prefs, admin_search_everything
AI and reports:    ai_costs_panel, monthly_ai_budget, reports_panel, zero_result_searches, usage_heatmap, top_users_board
"""
from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta

from . import features

on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocked_users(user_id INTEGER PRIMARY KEY, ts REAL NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS user_perms(user_id INTEGER NOT NULL, feature TEXT NOT NULL, allow INTEGER NOT NULL, PRIMARY KEY(user_id, feature));
CREATE TABLE IF NOT EXISTS user_quota(user_id INTEGER PRIMARY KEY, downloads INTEGER NOT NULL DEFAULT -1, songs INTEGER NOT NULL DEFAULT -1);
CREATE TABLE IF NOT EXISTS admin_audit(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(tid TEXT PRIMARY KEY, user_id INTEGER NOT NULL, ua TEXT NOT NULL DEFAULT '', first REAL NOT NULL, last REAL NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS login_attempts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, who TEXT NOT NULL DEFAULT '', ok INTEGER NOT NULL,
  info TEXT NOT NULL DEFAULT '', ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS search_log(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL DEFAULT 0, q TEXT NOT NULL, n INTEGER NOT NULL,
  src TEXT NOT NULL DEFAULT 'movies', ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_search_q ON search_log(q);
CREATE TABLE IF NOT EXISTS broadcasts(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, target TEXT NOT NULL DEFAULT 'all', status TEXT NOT NULL DEFAULT 'draft',
  total INTEGER NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0,
  ts REAL NOT NULL, started REAL NOT NULL DEFAULT 0, ended REAL NOT NULL DEFAULT 0, at REAL NOT NULL DEFAULT 0, by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS msg_templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bot_texts(key TEXT PRIMARY KEY, text TEXT NOT NULL);
"""
SECRET_RX = re.compile(r"token|secret|session|passw|api_?key|otp|hash|pin|keystore|cookie", re.I)
HIDDEN_TABLES = {"api_keys", "otp", "app_logins", "link_codes", "sessions", "prefs_sync"}
ROLES = {"": "משתמש רגיל", "editor": "עורך תוכן", "sub_admin": "מנהל משנה"}
NOTIFY_CATS = {"errors": ("🚨 שגיאות ותקלות", ("🚨", "⚠️", "❌", "💥")), "users": ("👋 משתמשים חדשים", ("👋",)),
               "scans": ("✅ סריקות וקטלוג", ("✅ סריקת", "🗞", "🆕")), "system": ("💾 דיסק, מפתחות וגיבויים", ("💾", "🔑", "🧠")),
               "requests": ("🙋 בקשות ומשוב", ("🙋", "💬", "🕶", "🎫", "🐞"))}
TEXTS = {  # edit_all_texts: the bot's main messages, editable in the panel (the rest keep their wording)
    "not_allowed": "⛔ אין לך הרשאה להשתמש בבוט הזה. שלחתי למנהל בקשה לאישור.",
    "blocked": "⛔ הגישה שלך לבוט נחסמה.",
    "feature_off": "התכונה כבויה כרגע.",
    "welcome_extra": "",
    "movie_not_found": "🔎 לא מצאתי סרט או סדרה בשם \"{q}\". נסה מילה אחרת, באנגלית או בעברית.",
    "feedback_thanks": "🙏 תודה! המשוב נשלח למנהל.",
    "download_limit": "הגעת למגבלה היומית: {limit} הורדות ביום. מחר תוכלו שוב.",
    "support_opened": "🎫 הפנייה נפתחה (#{id}). המנהל יענה כאן.",
}


class RingLog(logging.Handler):
    """live_log: the last records of the server log, in memory (secrets are masked)."""
    def __init__(self, n: int = 600):
        super().__init__(logging.INFO)
        self.buf: collections.deque = collections.deque(maxlen=n)

    def emit(self, rec):
        try:
            msg = self.format(rec)
        except Exception:  # noqa: BLE001
            msg = str(rec.msg)
        msg = re.sub(r"bot\d+:[\w-]{20,}", "bot***", msg)
        msg = re.sub(r"(?i)(token|key|secret|session)=\S+", r"\1=***", msg)
        self.buf.append({"ts": rec.created, "level": rec.levelname, "name": rec.name, "msg": msg[:1500]})


RING = RingLog()
RING.setFormatter(logging.Formatter("%(message)s"))


class AdminX:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            c = self.db.conn
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
            if have and "role" not in have:
                c.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT ''")
            if have and "admin_note" not in have:
                c.execute("ALTER TABLE users ADD COLUMN admin_note TEXT NOT NULL DEFAULT ''")
            c.commit()
        root = logging.getLogger()
        if RING not in root.handlers:
            root.addHandler(RING)
        self.bc_tasks: dict[int, asyncio.Task] = {}

    # ================================================================ access: block, roles, permissions, quotas
    def is_blocked(self, uid: int) -> bool:
        return on("user_block") and bool(self.db.one("SELECT 1 FROM blocked_users WHERE user_id=?", (uid,)))

    def block(self, uid: int, val: bool, note: str = "") -> None:
        if not on("user_block"):
            raise ValueError("התכונה כבויה כרגע")
        if val and uid in self.hub.s.admin_ids:
            raise ValueError("אי אפשר לחסום מנהל")
        if val:
            self.db.x("INSERT OR REPLACE INTO blocked_users(user_id,ts,note) VALUES(?,?,?)", (uid, time.time(), note[:80]))
        else:
            self.db.x("DELETE FROM blocked_users WHERE user_id=?", (uid,))

    def role(self, uid: int) -> str:
        if not on("roles"):
            return ""
        r = self.db.one("SELECT role FROM users WHERE id=?", (uid,))
        return (r["role"] or "") if r else ""

    def set_role(self, uid: int, role: str) -> str:
        if not on("roles"):
            raise ValueError("התכונה כבויה כרגע")
        if role not in ROLES:
            raise ValueError("תפקיד לא מוכר")
        self.hub.community.seen(uid)
        self.db.x("UPDATE users SET role=? WHERE id=?", (role, uid))
        return role

    def can_edit(self, uid: int) -> bool:
        return uid in self.hub.s.admin_ids or self.role(uid) in ("editor", "sub_admin")

    def perm(self, uid: int | None, key: str) -> bool | None:
        """per_feature_permission: True / False for this user, or None (as everyone)."""
        if not uid or not on("per_feature_permission"):
            return None
        r = self.db.one("SELECT allow FROM user_perms WHERE user_id=? AND feature=?", (uid, key))
        return None if not r else bool(r["allow"])

    def perms(self, uid: int) -> dict:
        return {r["feature"]: bool(r["allow"]) for r in self.db.q("SELECT feature, allow FROM user_perms WHERE user_id=?", (uid,))}

    def set_perm(self, uid: int, key: str, allow: bool | None) -> None:
        if not on("per_feature_permission"):
            raise ValueError("התכונה כבויה כרגע")
        if not self.hub.core.reg.has(key):
            raise ValueError("תכונה לא מוכרת")
        if allow is None:
            self.db.x("DELETE FROM user_perms WHERE user_id=? AND feature=?", (uid, key))
        else:
            self.db.x("INSERT OR REPLACE INTO user_perms(user_id,feature,allow) VALUES(?,?,?)", (uid, key, 1 if allow else 0))
        self.hub.core.policy._user_changed(uid) if hasattr(self.hub.core.policy, "_user_changed") else None

    def quota_override(self, uid: int, kind: str) -> int | None:
        if not on("personal_quota"):
            return None
        r = self.db.one("SELECT * FROM user_quota WHERE user_id=?", (uid,))
        v = r[kind] if r else -1
        return None if v is None or v < 0 else int(v)

    def set_quota(self, uid: int, downloads: int | None, songs: int | None) -> dict:
        if not on("personal_quota"):
            raise ValueError("התכונה כבויה כרגע")
        cur = self.db.one("SELECT * FROM user_quota WHERE user_id=?", (uid,))
        d = cur["downloads"] if cur else -1
        s = cur["songs"] if cur else -1
        d = d if downloads is None else int(downloads)
        s = s if songs is None else int(songs)
        self.db.x("INSERT OR REPLACE INTO user_quota(user_id,downloads,songs) VALUES(?,?,?)", (uid, d, s))
        return {"downloads": d, "songs": s}

    # ================================================================ users_panel
    def users(self, q: str = "", limit: int = 60) -> list[dict]:
        args: list = []
        where = ""
        if q.strip().startswith("#") and len(q.strip()) > 1 and on("admin_user_tags"):      # wave 7 C: #tag
            where, args = "WHERE id IN (SELECT user_id FROM user_tags WHERE tag=?)", [q.strip()[1:]]
        elif q.strip():
            qq = q.strip().lstrip("@")
            where = "WHERE CAST(id AS TEXT) LIKE ? OR name LIKE ? OR username LIKE ?" + (" OR nickname LIKE ?" if self._col("users", "nickname") else "")
            args = [f"%{qq}%"] * (4 if self._col("users", "nickname") else 3)
        rows = self.db.q(f"SELECT * FROM users {where} ORDER BY last_seen DESC LIMIT ?", (*args, limit))
        blocked = {r["user_id"] for r in self.db.q("SELECT user_id FROM blocked_users")}
        tags: dict[int, list[str]] = {}
        if on("admin_user_tags") and rows:
            for t in self.db.q(f"SELECT user_id, tag FROM user_tags WHERE user_id IN ({','.join('?' * len(rows))})", tuple(r["id"] for r in rows)):
                tags.setdefault(t["user_id"], []).append(t["tag"])
        return [{"id": r["id"], "name": self.hub.community.display(r["id"]), "username": r["username"], "first_seen": r["first_seen"],
                 "last_seen": r["last_seen"], "uses": r["uses"], "role": r["role"] if "role" in r.keys() else "", "blocked": r["id"] in blocked,
                 "tags": tags.get(r["id"], []), "inactive": bool(r["inactive"]) if "inactive" in r.keys() else False,
                 "note": bool(r["admin_note"]) if "admin_note" in r.keys() and on("admin_user_notes") else False}
                for r in rows]

    def user_card(self, uid: int) -> dict:
        u = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        if not u:
            raise ValueError("המשתמש לא נמצא")
        n = lambda sql: self.db.one(sql, (uid,))["c"] if self._has(sql.split("FROM ")[1].split()[0]) else 0  # noqa: E731
        out = {"id": uid, "name": self.hub.community.display(uid), "username": u["username"], "first_seen": u["first_seen"], "last_seen": u["last_seen"],
               "uses": u["uses"], "days": u["days"], "role": u["role"] if "role" in u.keys() else "", "note": u["admin_note"] if "admin_note" in u.keys() else "",
               "titles": n("SELECT COUNT(*) c FROM sent_log WHERE user_id=?"), "plays": n("SELECT COUNT(*) c FROM music_plays WHERE user_id=?"),
               "song_downloads": n("SELECT COUNT(*) c FROM music_downloads WHERE user_id=?"), "chats": n("SELECT COUNT(*) c FROM chat_log WHERE user_id=? AND role='user'"),
               "ai_cost": round((self.db.one("SELECT SUM(cost) c FROM chat_log WHERE user_id=?", (uid,))["c"] or 0), 4),
               "blocked": self.is_blocked(uid), "perms": self.perms(uid), "quota": dict(self.db.one("SELECT * FROM user_quota WHERE user_id=?", (uid,)) or {}),
               "invited": self.hub.community.invited(uid)}
        if on("device_sessions"):
            out["sessions"] = self.sessions(uid)
        more = getattr(self.hub, "more", None)
        if more:                                                   # wave 7 C
            if on("admin_user_tags"):
                out["tags"] = more.tags(uid)
            if on("admin_user_card"):
                out["history"] = more.history(uid)
            out["inactive"] = bool(u["inactive"]) if "inactive" in u.keys() else False
        return out

    def set_note(self, uid: int, note: str) -> None:
        self.db.x("UPDATE users SET admin_note=? WHERE id=?", (note.strip()[:300], uid))

    # ================================================================ device_sessions, login_attempts, audit_log
    @staticmethod
    def tid(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()[:16]

    def touch_session(self, uid: int, token: str, ua: str) -> bool:
        """-> False when this device was signed out from the panel."""
        if not on("device_sessions"):
            return True
        t = self.tid(token)
        r = self.db.one("SELECT revoked, last FROM sessions WHERE tid=?", (t,))
        if r and r["revoked"]:
            return False
        if not r:
            self.db.x("INSERT OR IGNORE INTO sessions(tid,user_id,ua,first,last) VALUES(?,?,?,?,?)", (t, uid, ua[:160], time.time(), time.time()), mark_dirty=False)
        elif time.time() - r["last"] > 300:
            self.db.x("UPDATE sessions SET last=? WHERE tid=?", (time.time(), t), mark_dirty=False)
        return True

    def sessions(self, uid: int | None = None) -> list[dict]:
        rows = self.db.q("SELECT * FROM sessions" + (" WHERE user_id=?" if uid else "") + " ORDER BY last DESC LIMIT 100", (uid,) if uid else ())
        return [dict(r) for r in rows]

    def revoke(self, tid: str) -> None:
        self.db.x("UPDATE sessions SET revoked=1 WHERE tid=?", (tid,))

    def login_attempt(self, kind: str, who: str, ok: bool, info: str = "") -> None:
        if on("login_attempts"):
            self.db.x("INSERT INTO login_attempts(kind,who,ok,info,ts) VALUES(?,?,?,?,?)", (kind, str(who)[:60], 1 if ok else 0, info[:200], time.time()),
                      mark_dirty=False)
            self.db.x("DELETE FROM login_attempts WHERE ts<?", (time.time() - 30 * 86400,), mark_dirty=False)

    def attempts(self, only_failed: bool = True) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM login_attempts" + (" WHERE ok=0" if only_failed else "") + " ORDER BY ts DESC LIMIT 200")]

    def audit(self, uid: int, action: str, detail: str = "") -> None:
        if on("audit_log"):
            self.db.x("INSERT INTO admin_audit(user_id,action,detail,ts) VALUES(?,?,?,?)", (uid, action[:120], detail[:400], time.time()), mark_dirty=False)

    def audits(self, limit: int = 200) -> list[dict]:
        return [dict(r, who=self.hub.community.display(r["user_id"])) for r in self.db.q("SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?", (limit,))]

    # ================================================================ live_dashboard, usage_heatmap, top_users_board
    def dashboard(self) -> dict:
        now = time.time()
        cnt = lambda sql, a=(): self.db.one(sql, a)["c"]  # noqa: E731
        aw = self.hub.more.active_users_where() if getattr(self.hub, "more", None) else "1"          # wave 7 C: purge_blocked_users
        out = {"active": {d: cnt(f"SELECT COUNT(*) c FROM users WHERE last_seen>? AND {aw}", (now - d * 86400,)) for d in (1, 7, 30)},
               "users": cnt(f"SELECT COUNT(*) c FROM users WHERE {aw}"), "jobs": len([j for j in self.hub.jobs.items.values() if j.active]) if getattr(self.hub, "jobs", None) else 0}
        try:
            out["load"] = round(os.getloadavg()[0], 2)
        except OSError:
            out["load"] = None
        out["memory_mb"] = self._mem_mb()
        try:
            out["db_mb"] = round(os.path.getsize(self.db.path) / 2**20, 1) if self.db.path != ":memory:" else 0
        except OSError:
            out["db_mb"] = 0
        out["errors_hour"] = len([t for t in getattr(self.hub.community, "_errors", []) if now - t < 3600])
        days = [(datetime.now() - timedelta(days=i)).date().isoformat() for i in range(29, -1, -1)]
        series = {d: {"titles": 0, "plays": 0, "ai": 0} for d in days}
        since = now - 30 * 86400
        for table, key in (("sent_log", "titles"), ("music_plays", "plays")):
            if self._has(table):
                for r in self.db.q(f"SELECT date(ts,'unixepoch','localtime') d, COUNT(*) c FROM {table} WHERE ts>? GROUP BY d", (since,)):
                    if r["d"] in series:
                        series[r["d"]][key] = r["c"]
        for r in self.db.q("SELECT day d, SUM(calls) c FROM usage_daily WHERE day>=? GROUP BY day", (days[0],)):
            if r["d"] in series:
                series[r["d"]]["ai"] = r["c"]
        out["series"] = [{"day": d, **v} for d, v in series.items()]
        return out

    @staticmethod
    def _mem_mb() -> float | None:
        try:
            import resource
            return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        except Exception:  # noqa: BLE001
            return None

    def _events(self, since: float):
        for table in ("sent_log", "music_plays"):
            if self._has(table):
                yield from self.db.q(f"SELECT user_id, ts FROM {table} WHERE ts>?", (since,))
        yield from self.db.q("SELECT user_id, ts FROM chat_log WHERE role='user' AND ts>?", (since,))

    def heatmap(self, days: int = 30) -> list[list[int]]:
        from .community import now_il
        tz = now_il().tzinfo
        grid = [[0] * 24 for _ in range(7)]
        for r in self._events(time.time() - days * 86400):
            d = datetime.fromtimestamp(r["ts"], tz)
            grid[(d.weekday() + 1) % 7][d.hour] += 1          # 0 = Sunday
        return grid

    def top_users(self, days: int = 7, n: int = 15) -> list[dict]:
        c: collections.Counter = collections.Counter()
        for r in self._events(time.time() - days * 86400):
            c[r["user_id"]] += 1
        return [{"id": u, "name": self.hub.community.display(u), "actions": k} for u, k in c.most_common(n)]

    # ================================================================ search_log (reports_panel, zero_result_searches)
    def log_search(self, uid: int, q: str, n: int, src: str = "movies") -> None:
        if (on("zero_result_searches") or on("reports_panel") or on("top_searches") or on("wanted_no_file")) and q.strip():
            self.db.x("INSERT INTO search_log(user_id,q,n,src,ts) VALUES(?,?,?,?,?)", (uid, " ".join(q.split())[:100].lower(), n, src, time.time()),
                      mark_dirty=False)

    def zero_results(self, days: int = 30, n: int = 50) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT q, COUNT(*) c, COUNT(DISTINCT user_id) users, MAX(ts) last FROM search_log WHERE n=0 AND ts>? "
                                            "GROUP BY q ORDER BY c DESC LIMIT ?", (time.time() - days * 86400, n))]

    def reports(self) -> dict:
        since = time.time() - 30 * 86400
        out = {"top_titles": [dict(r) for r in self.db.q("SELECT m.id, m.title, COUNT(*) c FROM sent_log s JOIN movies m ON m.id=s.movie_id WHERE s.ts>? "
                                                          "GROUP BY s.movie_id ORDER BY c DESC LIMIT 15", (since,))] if self._has("sent_log") else [],
               "top_songs": [dict(r) for r in self.db.q("SELECT t.id, t.title, t.artist, COUNT(*) c FROM music_plays p JOIN music_tracks t ON t.id=p.track_id "
                                                         "WHERE p.ts>? GROUP BY p.track_id ORDER BY c DESC LIMIT 15", (since,))] if self._has("music_plays") else [],
               "zero": self.zero_results(30, 20)}
        hours = [0] * 24
        for row in self.heatmap(30):
            for h, v in enumerate(row):
                hours[h] += v
        out["peak_hours"] = hours
        return out

    # ================================================================ review_lists, catalog_editor, music_library_panel, stores_panel
    def review(self) -> dict:
        q = lambda sql: [dict(r) for r in self.db.q(sql)]  # noqa: E731
        return {"no_poster": q("SELECT id, title, year FROM movies WHERE hidden=0 AND rvis(id) AND (poster='' OR poster IS NULL) ORDER BY added DESC LIMIT 60"),
                "guessed": q("SELECT m.id, m.title, m.year FROM movies m WHERE m.hidden=0 AND rvis(m.id) AND (m.tmdb_id IS NULL OR m.tmdb_id=0) ORDER BY m.added DESC LIMIT 60"),
                "suspicious": [dict(r) for r in self.db.q("SELECT id, title, year FROM movies WHERE hidden=0 AND rvis(id) ORDER BY added DESC LIMIT 3000")
                               if len(r["title"]) < 3 or re.fullmatch(r"[\d\W_]+", r["title"] or "") or re.search(r"\.(mkv|mp4|avi)$|www\.|@|\[|\]", r["title"], re.I)][:60]}

    def titles(self, q: str = "", limit: int = 40) -> list[dict]:
        if q.strip():
            items = self.hub.movies.browse(q=q, limit=limit)["items"]
            ids = [c["id"] for c in items]
            hidden = [dict(r) for r in self.db.q("SELECT id, title, year, type, 1 hidden FROM movies WHERE hidden=1 AND title LIKE ? LIMIT 10", (f"%{q.strip()}%",))]
            rows = {r["id"]: r for r in self.db.q(f"SELECT id, title, year, type, hidden FROM movies WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))} if ids else {}
            return [dict(rows[i]) for i in ids if i in rows] + hidden
        return [dict(r) for r in self.db.q("SELECT id, title, year, type, hidden FROM movies ORDER BY added DESC LIMIT ?", (limit,))]

    def songs(self, q: str = "", status: str = "", limit: int = 60) -> list[dict]:
        where, args = [], []
        if q.strip():
            where.append("(title LIKE ? OR artist LIKE ?)")
            args += [f"%{q.strip()}%"] * 2
        if status:
            where.append("status=?")
            args.append(status)
        return [dict(r) for r in self.db.q("SELECT id, title, artist, status, plays, size, error FROM music_tracks" + (" WHERE " + " AND ".join(where) if where else "")
                                            + " ORDER BY plays DESC, id DESC LIMIT ?", (*args, limit))]

    def delete_song(self, tid: int) -> None:
        with self.db._lock:
            c = self.db.conn
            for t in ("music_likes", "music_recent", "music_downloads", "music_playlist_items", "music_plays", "song_tags", "song_bookmarks", "music_lyrics", "music_peaks"):
                if c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone():
                    c.execute(f"DELETE FROM {t} WHERE track_id=?", (tid,))
            c.execute("DELETE FROM music_tracks WHERE id=?", (tid,))
            c.commit()

    def stores(self) -> dict:
        out = {}
        ms = self.hub.movies.store()
        if ms:
            r = self.db.one("SELECT COUNT(*) c, SUM(size) s FROM movie_sources WHERE src='lib'")
            out["movies"] = {"id": ms["id"], "title": ms.get("title", ""), "files": r["c"], "gb": round((r["s"] or 0) / 2**30, 2)}
        mu = self.hub.music.store()
        if mu:
            r = self.db.one("SELECT COUNT(*) c, SUM(size) s FROM music_tracks WHERE status='ready' AND chat_id=?", (int(mu["id"]),))
            out["music"] = {"id": mu["id"], "title": mu.get("title", ""), "files": r["c"], "gb": round((r["s"] or 0) / 2**30, 2)}
        try:
            out["health"] = json.loads(self.db.meta_get("store_health", "") or "{}")
        except ValueError:
            out["health"] = {}
        return out

    # ================================================================ ai_costs_panel, monthly_ai_budget
    def month_cost(self) -> float:
        start = datetime.now().replace(day=1).date().isoformat()
        return round(self.db.one("SELECT SUM(cost) c FROM usage_daily WHERE day>=?", (start,))["c"] or 0, 4)

    def budget(self) -> float:
        try:
            return float(self.db.meta_get("ai_budget", "0") or 0)
        except ValueError:
            return 0.0

    def over_budget(self) -> bool:
        """monthly_ai_budget: paid models stop when the month's cost reached the budget (free ones go on)."""
        b = self.budget()
        return on("monthly_ai_budget") and b > 0 and self.month_cost() >= b

    def ai_costs(self) -> dict:
        provs = self.hub.router.list_providers()
        return {"month_cost": self.month_cost(), "budget": self.budget(), "over": self.over_budget(), "providers": provs,
                "by_user": [dict(r, name=self.hub.community.display(r["user_id"])) for r in self.db.q(
                    "SELECT user_id, SUM(cost) cost, COUNT(*) msgs FROM chat_log WHERE ts>? AND cost>0 GROUP BY user_id ORDER BY cost DESC LIMIT 15",
                    (time.time() - 30 * 86400,))]}

    # ================================================================ broadcast (+ templates)
    def bc_create(self, text: str, target: str = "all", by: int = 0, at: float = 0) -> int:
        if not on("broadcast"):
            raise ValueError("התכונה כבויה כרגע")
        text = text.strip()[:3500]
        if not text:
            raise ValueError("ההודעה ריקה")
        if getattr(self.hub, "more", None):
            target = self.hub.more.check_target(target)                          # wave 7 C: targeted_broadcast
        return self.db.x("INSERT INTO broadcasts(text,target,status,ts,at,by) VALUES(?,?,?,?,?,?)", (text, target or "all", "draft", time.time(), at, by))

    def bc_targets(self, target: str) -> list[int]:
        now = time.time()
        if target.startswith("tag:"):
            return [r["user_id"] for r in self.db.q("SELECT user_id FROM user_tags WHERE tag=?", (target[4:],))] if self._has("user_tags") else []
        if target == "active7":
            return [r["id"] for r in self.db.q("SELECT id FROM users WHERE last_seen>?", (now - 7 * 86400,))]
        if target == "active30":
            return [r["id"] for r in self.db.q("SELECT id FROM users WHERE last_seen>?", (now - 30 * 86400,))]
        if target == "admins":
            return sorted(self.hub.s.admin_ids)
        if target in ("new7", "idle30") and getattr(self.hub, "more", None):        # wave 7 C: targeted_broadcast
            return self.hub.more.targets(target)
        if target.isdigit():
            return [int(target)]
        q = "SELECT id FROM users" + (" WHERE COALESCE(inactive,0)=0" if self._col("users", "inactive") else "")
        return [r["id"] for r in self.db.q(q)]

    def bc_start(self, bid: int) -> None:
        r = self.db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        if not r:
            raise ValueError("ההודעה לא נמצאה")
        if r["status"] in ("running", "done"):
            raise ValueError("כבר נשלחה")
        self.db.x("UPDATE broadcasts SET status='running', started=? WHERE id=?", (time.time(), bid))
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self.bc_tasks[bid] = loop.create_task(self.bc_run(bid))

    async def bc_run(self, bid: int) -> dict:
        r = self.db.one("SELECT * FROM broadcasts WHERE id=?", (bid,))
        users = self.bc_targets(r["target"])
        self.db.x("UPDATE broadcasts SET total=?, status='running' WHERE id=?", (len(users), bid))
        sent = failed = blocked = 0
        for i, uid in enumerate(users):
            try:
                await self.hub.tg.send_message(uid, r["text"])
                sent += 1
            except Exception as e:  # noqa: BLE001
                desc = str(getattr(e, "description", e)).lower()
                if "blocked" in desc or "deactivated" in desc or "forbidden" in desc:
                    blocked += 1
                    self.mark_inactive(uid)
                else:
                    failed += 1
            if i % 10 == 0:
                self.db.x("UPDATE broadcasts SET sent=?, failed=?, blocked=? WHERE id=?", (sent, failed, blocked, bid), mark_dirty=False)
            await asyncio.sleep(0.05)
        self.db.x("UPDATE broadcasts SET sent=?, failed=?, blocked=?, status='done', ended=? WHERE id=?", (sent, failed, blocked, time.time(), bid))
        return {"sent": sent, "failed": failed, "blocked": blocked}

    def mark_inactive(self, uid: int) -> None:
        """purge_blocked_users (wave 7 C) reads this: a user who blocked the bot leaves the statistics."""
        if not self._col("users", "inactive"):
            with self.db._lock:
                self.db.conn.execute("ALTER TABLE users ADD COLUMN inactive INTEGER NOT NULL DEFAULT 0")
                self.db.conn.commit()
        self.db.x("UPDATE users SET inactive=1 WHERE id=?", (uid,), mark_dirty=False)

    def bcs(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM broadcasts ORDER BY id DESC LIMIT 30")]

    def templates(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM msg_templates ORDER BY name")]

    def save_template(self, name: str, text: str, tid: int | None = None) -> int:
        if not on("broadcast_templates"):
            raise ValueError("התכונה כבויה כרגע")
        name, text = name.strip()[:60], text.strip()[:3500]
        if not name or not text:
            raise ValueError("שם וטקסט")
        if tid:
            self.db.x("UPDATE msg_templates SET name=?, text=? WHERE id=?", (name, text, tid))
            return tid
        return self.db.x("INSERT INTO msg_templates(name,text) VALUES(?,?)", (name, text))

    def del_template(self, tid: int) -> None:
        self.db.x("DELETE FROM msg_templates WHERE id=?", (tid,))

    # ================================================================ texts, branding, banner, notify prefs
    def text(self, key: str, **kw) -> str:
        t = TEXTS.get(key, "")
        if on("edit_all_texts"):
            r = self.db.one("SELECT text FROM bot_texts WHERE key=?", (key,))
            if r and r["text"].strip():
                t = r["text"]
        try:
            return t.format(**kw) if kw else t
        except (KeyError, IndexError, ValueError):
            return t

    def texts(self) -> list[dict]:
        cur = {r["key"]: r["text"] for r in self.db.q("SELECT * FROM bot_texts")}
        return [{"key": k, "default": v, "text": cur.get(k, "")} for k, v in TEXTS.items()]

    def set_text(self, key: str, text: str) -> None:
        if not on("edit_all_texts"):
            raise ValueError("התכונה כבויה כרגע")
        if key not in TEXTS:
            raise ValueError("טקסט לא מוכר")
        self.db.x("INSERT OR REPLACE INTO bot_texts(key,text) VALUES(?,?)", (key, text.strip()[:1500]))

    def branding(self) -> dict:
        try:
            return json.loads(self.db.meta_get("branding", "") or "{}")
        except ValueError:
            return {}

    def set_branding(self, name: str = "", color: str = "", welcome: str = "") -> dict:
        if not on("branding"):
            raise ValueError("התכונה כבויה כרגע")
        if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("צבע בפורמט #RRGGBB")
        b = {"name": name.strip()[:40], "color": color, "welcome": welcome.strip()[:1000]}
        self.db.meta_set("branding", json.dumps(b, ensure_ascii=False))
        return b

    def banner(self) -> dict:
        try:
            b = json.loads(self.db.meta_get("announce", "") or "{}")
        except ValueError:
            return {}
        return b if b.get("text") and (not b.get("until") or b["until"] > time.time()) else {}

    def set_banner(self, text: str, hours: float = 0) -> dict:
        if not on("announcement_banner"):
            raise ValueError("התכונה כבויה כרגע")
        b = {"text": text.strip()[:300], "until": time.time() + hours * 3600 if hours else 0, "id": int(time.time())}
        self.db.meta_set("announce", json.dumps(b, ensure_ascii=False))
        return b

    def extras(self, viewer) -> dict:
        out = {}
        if on("announcement_banner") and self.banner():
            out["announce"] = self.banner()
        if on("branding") and self.branding():
            b = self.branding()
            out["branding"] = {"name": b.get("name", ""), "color": b.get("color", "")}
        return out

    def notify_prefs(self) -> dict:
        try:
            off = set(json.loads(self.db.meta_get("admin_notify_off", "") or "[]"))
        except ValueError:
            off = set()
        return {k: {"label": v[0], "on": k not in off} for k, v in NOTIFY_CATS.items()}

    def set_notify_prefs(self, off: list[str]) -> None:
        self.db.meta_set("admin_notify_off", json.dumps([k for k in off if k in NOTIFY_CATS]))

    def notify_allowed(self, text: str) -> bool:
        """admin_notify_prefs: a message of a muted category is not sent to the admins (buttons messages always are)."""
        if not on("admin_notify_prefs"):
            return True
        prefs = self.notify_prefs()
        t = text.lstrip()
        for k, (_, prefixes) in NOTIFY_CATS.items():
            if any(t.startswith(p) for p in prefixes):
                return prefs[k]["on"]
        return True

    # ================================================================ admin_search_everything
    def search_all(self, q: str) -> dict:
        q = q.strip()
        if not q:
            return {"users": [], "titles": [], "songs": [], "features": []}
        feats = [{"key": f["key"], "name": f["name"], "state": f["state"]} for f in self.hub.core.reg.all()
                 if q.lower() in f["key"].lower() or q in (f.get("name") or "")][:15]
        return {"users": self.users(q, 10), "titles": self.titles(q, 10), "songs": self.songs(q, limit=10), "features": feats}

    # ================================================================ settings_import_export, db_browser
    def export_settings(self) -> dict:
        meta = {r["k"]: r["v"] for r in self.db.q("SELECT k, v FROM meta") if not SECRET_RX.search(r["k"])
                and not re.search(r":\d{3,}", r["k"]) and not r["k"].startswith(("seed:", "movies_", "media_scan:", "dlcount:"))}
        return {"version": 1, "exported": datetime.now().isoformat(timespec="seconds"), "features": self.hub.core.reg.export(), "meta": meta}

    def import_settings(self, data: dict, by: int = 0) -> dict:
        n = 0
        for k, v in (data.get("meta") or {}).items():
            if isinstance(k, str) and isinstance(v, str) and not SECRET_RX.search(k) and len(v) < 20000:
                self.db.meta_set(k, v)
                n += 1
        res = self.hub.core.reg.import_(data["features"], by) if isinstance(data.get("features"), dict) else {}
        return {"meta": n, "features": res}

    def tables(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts%' ORDER BY name"):
            if r["name"] in HIDDEN_TABLES:
                continue
            out.append({"name": r["name"], "rows": self.db.one(f'SELECT COUNT(*) c FROM "{r["name"]}"')["c"]})
        return out

    def rows(self, table: str, offset: int = 0, limit: int = 50, q: str = "") -> dict:
        names = {t["name"] for t in self.tables()}
        if table not in names:
            raise ValueError("טבלה לא מוכרת")
        cols = [r["name"] for r in self.db.q(f'PRAGMA table_info("{table}")')]
        where, args = "", []
        if q.strip():
            text_cols = [c for c in cols if not SECRET_RX.search(c)]
            where = "WHERE " + " OR ".join(f'CAST("{c}" AS TEXT) LIKE ?' for c in text_cols)
            args = [f"%{q.strip()}%"] * len(text_cols)
        rows = self.db.q(f'SELECT * FROM "{table}" {where} LIMIT ? OFFSET ?', (*args, min(limit, 200), max(offset, 0)))
        out = []
        for r in rows:
            out.append({c: ("***" if SECRET_RX.search(c) or (table == "meta" and c == "v" and SECRET_RX.search(str(r["k"]))) else
                            (str(r[c])[:300] if r[c] is not None else None)) for c in cols})
        return {"columns": cols, "rows": out}

    # ================================================================ health_check_page, live_log, daily_auto_backup
    async def health(self) -> list[dict]:
        from .doctor import online_checks, static_checks
        checks = static_checks(self.hub.s)
        try:
            checks += await asyncio.wait_for(online_checks(self.hub.s, self.hub.tg), 20)
        except Exception as e:  # noqa: BLE001
            checks.append(("warn", "בדיקות רשת", f"לא הושלמו: {type(e).__name__}"))
        keys = self.hub.router.list_providers()
        usable = sum(1 for p in keys for k in p.get("keys", []) if k.get("enabled") and not k.get("cooldown"))
        checks.append(("ok" if usable else "bad", "מפתחות AI זמינים", str(usable)))
        checks.append(("ok" if self.hub.tguser.configured() else "warn", "חשבון הטלגרם שלך (לסריקות)", "מחובר" if self.hub.tguser.configured() else "לא מוגדר"))
        try:
            import shutil
            du = shutil.disk_usage(os.path.dirname(os.path.abspath(self.db.path)) if self.db.path != ":memory:" else ".")
            free = du.free / du.total
            checks.append(("ok" if free > 0.15 else "warn" if free > 0.05 else "bad", "מקום פנוי בדיסק", f"{free * 100:.0f}% ({du.free // 2**30} GB)"))
        except OSError:
            pass
        return [{"level": c[0], "name": c[1], "detail": c[2]} for c in checks]

    def log(self, level: str = "", q: str = "", limit: int = 300) -> list[dict]:
        order = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}
        lv = order.get(level.upper(), 0)
        items = [x for x in RING.buf if order.get(x["level"], 1) >= lv and (not q or q.lower() in x["msg"].lower())]
        return items[-limit:]

    async def daily_backup(self, bot) -> bool:
        """daily_auto_backup: once a day a backup to the first admin, and the last 7 kept in data/backups."""
        if not on("daily_auto_backup"):
            return False
        today = features.today()
        if self.db.meta_get("backup:day", "") == today:
            return False
        self.db.meta_set("backup:day", today)
        admin = sorted(self.hub.s.admin_ids)[0] if self.hub.s.admin_ids else 0
        v = getattr(self.hub, "vault", None)
        in_vault = bool(v is not None and v.ready() and v.topic("backups"))
        if admin:
            bot._backup_quiet = in_vault                       # 2.31.0: with a storage group the backup goes to 🗄 only
            try:
                await bot.send_backup(admin)
            finally:
                bot._backup_quiet = False
        if self.db.path != ":memory:":
            d = os.path.join(os.path.dirname(os.path.abspath(self.db.path)), "backups")
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"daily-{today}.db")
            self.db.snapshot(p)
            if on("backup_compress"):                         # wave 8: kept gzipped
                import gzip
                import shutil as _sh
                with open(p, "rb") as src, gzip.open(p + ".gz", "wb", 6) as dst:
                    _sh.copyfileobj(src, dst)
                os.remove(p)
            old = sorted(f for f in os.listdir(d) if f.startswith("daily-") and (f.endswith(".db") or f.endswith(".db.gz")))
            for f in old[:-(1 if in_vault else 7)]:            # with 🗄 only the newest stays on the server
                try:
                    os.remove(os.path.join(d, f))
                except OSError:
                    pass
        return True

    # ================================================================ helpers
    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)))

    def _col(self, t: str, c: str) -> bool:
        return any(r["name"] == c for r in self.db.q(f'PRAGMA table_info("{t}")'))
