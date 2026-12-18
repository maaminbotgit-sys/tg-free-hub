"""Wave 8, part C (2.22.0): security and privacy. Every idea is behind its own switch; off = exactly the old behavior.

Sign-in:        session_expiry, token_rotation, ip_throttle_login, suspicious_login, dup_account_guard, admin_allowlist
The panel:      admin_2step, admin_action_confirm, two_admin_approval, csrf_admin, hide_user_ids
HTTP:           rate_limit_api, anti_scrape, security_headers, input_validation, hide_stack_traces, cors_tighten
Content:        sanitize_free_text, age_gate, content_report, takedown_requests, terms_privacy_pages
Files:          safe_downloads, block_executables, audit_download_urls, upload_zip_scan, signed_urls
Privacy:        privacy_forget_me, data_export_user, secret_scan_logs
Audits:         env_secrets_audit, encrypt_secrets_db, dep_vuln_scan
"""
from __future__ import annotations

import asyncio
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import time

from . import features

on = features.on
log = logging.getLogger("hub.sec")

SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_actions(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, by_uid INTEGER NOT NULL,
  approved_by INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS content_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, kind TEXT NOT NULL, ref INTEGER NOT NULL,
  reason TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open', ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS takedowns(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT NOT NULL, work TEXT NOT NULL,
  target TEXT NOT NULL, movie_id INTEGER NOT NULL DEFAULT 0, claim TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', decision TEXT NOT NULL DEFAULT '',
  decided_by INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL, decided_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS dl_log(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_dl_log_ts ON dl_log(ts);
CREATE TABLE IF NOT EXISTS login_places(user_id INTEGER NOT NULL, place TEXT NOT NULL, first REAL NOT NULL, last REAL NOT NULL,
  PRIMARY KEY(user_id, place));
CREATE TABLE IF NOT EXISTS net_seen(net TEXT NOT NULL, user_id INTEGER NOT NULL, ts REAL NOT NULL, PRIMARY KEY(net, user_id));
"""

BAD_EXT = (".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".pif", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".ps1", ".jar", ".dll", ".cpl",
           ".hta", ".reg", ".lnk", ".sh", ".appx", ".msix", ".dmg", ".pkg", ".deb", ".rpm")
DANGEROUS = ("/api/admin/restore", "/api/admin/settings/import", "/api/admin/restart", "/api/admin/rollback", "/api/admin/sec/rotate",
             "/api/admin/features/bulk", "/api/admin/groups/", "/api/admin/broadcast", "/api/admin/songs/", "/api/admin/movies/bulk",
             "/api/admin/movies/replace", "/api/admin/users/")
TWO_ADMIN = ("/api/admin/restore", "/api/admin/settings/import", "/api/admin/sec/rotate", "/api/admin/rollback")
REPORT_REASONS = {"adult": "תוכן למבוגרים", "violence": "אלימות קשה", "hate": "שנאה / הסתה", "spam": "ספאם / פרסום",
                  "illegal": "לא חוקי", "wrong": "תוכן שגוי / מטעה", "other": "אחר"}
SECRET_RX = re.compile(r"(bot\d{6,}:[\w-]{30,})|(\b(?:sk|gsk|csk|hf|ghp|github_pat|xox[bp]|cfut|cfat|cfk)[-_][\w-]{16,})|(\bAIza[\w-]{30,})|"
                       r"((?:token|key|secret|password|session|hash)\s*[=:]\s*)[^\s&\"',]{6,}", re.I)
BIDI_RX = re.compile("[‪-‮⁦-⁩​‎‏﻿]")
CTRL_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TAG_RX = re.compile(r"<\s*/?\s*[a-zA-Z][^>]{0,200}>")


def clean_text(text: str) -> str:
    """sanitize_free_text: no HTML tags, no control characters, no direction overrides (a classic way to fake a name)."""
    if not text or not on("sanitize_free_text"):
        return text
    text = TAG_RX.sub("", text)
    text = CTRL_RX.sub("", text)
    return BIDI_RX.sub("", text).strip()


class SecretFilter(logging.Filter):
    """secret_scan_logs: tokens and keys never reach the log (any handler)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not on("secret_scan_logs"):
            return True
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        clean = SECRET_RX.sub(lambda m: (m.group(4) or "") + "***", msg)
        if clean != msg:
            record.msg, record.args = clean, ()
        return True


class Throttle:
    """ip_throttle_login / anti_scrape / rate_limit_api: counts per key in a sliding window, with a short block."""

    def __init__(self):
        self.hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)
        self.blocked: dict[str, float] = {}

    def is_blocked(self, key: str) -> float:
        until = self.blocked.get(key, 0)
        if until and until > time.time():
            return until - time.time()
        self.blocked.pop(key, None)
        return 0

    def hit(self, key: str, limit: int, window: float, block: float) -> bool:
        """True = allowed. Over the limit inside the window -> blocked for `block` seconds."""
        if self.is_blocked(key):
            return False
        now = time.time()
        q = self.hits[key]
        while q and now - q[0] > window:
            q.popleft()
        q.append(now)
        if len(q) > limit:
            self.blocked[key] = now + block
            q.clear()
            return False
        if len(self.hits) > 20000:
            for k in list(self.hits)[:5000]:
                self.hits.pop(k, None)
        return True

    def clear(self, key: str) -> None:
        self.hits.pop(key, None)
        self.blocked.pop(key, None)


class Sec:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            c = self.db.conn
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
            for col, ddl in (("consent_at", "REAL NOT NULL DEFAULT 0"), ("age_ok", "INTEGER NOT NULL DEFAULT 0")):
                if have and col not in have:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            c.commit()
        self.login = Throttle()
        self.api = Throttle()
        self.ip = Throttle()
        root = logging.getLogger()
        if not any(isinstance(f, SecretFilter) for f in root.filters):
            f = SecretFilter()
            root.addFilter(f)
            for h in root.handlers:
                h.addFilter(f)

    # ================================================================ helpers
    @staticmethod
    def client_ip(request) -> str:
        h = getattr(request, "headers", {}) or {}
        fwd = (h.get("x-forwarded-for") or h.get("cf-connecting-ip") or "").split(",")[0].strip()
        if fwd:
            return fwd
        c = getattr(request, "client", None)
        return getattr(c, "host", "") or ""

    def _hash(self, v: str) -> str:
        return hmac.new(("net:" + self.hub.s.secret_key).encode(), v.encode(), hashlib.sha256).hexdigest()[:16]

    # ================================================================ tokens: session_expiry, token_rotation
    def token_ok(self, uid: int, iat: int) -> str:
        """'' = fine, else the reason the token is refused."""
        if on("token_rotation"):
            rot = float(self.db.meta_get("sec:rotated_at", "0") or 0)
            if rot and iat < rot:
                return "המנהל החליף את מפתחות הכניסה. צריך להיכנס מחדש."
        if on("session_expiry"):
            days = int(features.cfg("session_expiry", "days", 30) or 30)
            if not iat or time.time() - iat > days * 86400:
                return f"עברו יותר מ-{days} ימים מהכניסה. צריך להיכנס מחדש."
        return ""

    def rotate(self, by: int) -> float:
        now = time.time()
        self.db.meta_set("sec:rotated_at", str(now))
        try:
            self.db.x("UPDATE sessions SET revoked=1")
        except Exception:  # noqa: BLE001
            pass
        return now

    # ================================================================ ip_throttle_login
    def login_allowed(self, request, who: str = "") -> float:
        """0 = may try; else seconds to wait."""
        if not on("ip_throttle_login"):
            return 0
        return max(self.login.is_blocked("ip:" + self.client_ip(request)), self.login.is_blocked("who:" + who) if who else 0)

    def login_failed(self, request, who: str = "") -> None:
        if not on("ip_throttle_login"):
            return
        n = int(features.cfg("ip_throttle_login", "tries", 5) or 5)
        self.login.hit("ip:" + self.client_ip(request), n, 900, 900)
        if who:
            self.login.hit("who:" + who, n, 900, 900)

    def login_ok(self, request, who: str = "") -> None:
        self.login.clear("ip:" + self.client_ip(request))
        if who:
            self.login.clear("who:" + who)

    # ================================================================ suspicious_login, dup_account_guard
    @staticmethod
    def place_of(request) -> str:
        h = getattr(request, "headers", {}) or {}
        cc = (h.get("cf-ipcountry") or h.get("x-vercel-ip-country") or h.get("x-country-code") or "").upper()[:2]
        return f"cc:{cc}" if cc and cc != "XX" else ""

    async def on_app_seen(self, uid: int, request) -> None:
        ip = self.client_ip(request)
        if on("dup_account_guard") and ip:
            net = self._hash(".".join(ip.split(".")[:3]) if "." in ip else ip[:19])      # a /24 (or /64-ish), hashed: no address is kept
            self.db.x("INSERT OR IGNORE INTO net_seen(net,user_id,ts) VALUES(?,?,?)", (net, uid, time.time()), mark_dirty=False)
        if not on("suspicious_login"):
            return
        place = self.place_of(request) or (("net:" + self._hash(".".join(ip.split(".")[:2]))) if "." in ip else "")
        if not place:
            return
        known = self.db.q("SELECT place FROM login_places WHERE user_id=?", (uid,))
        self.db.x("INSERT INTO login_places(user_id,place,first,last) VALUES(?,?,?,?) ON CONFLICT(user_id,place) DO UPDATE SET last=excluded.last",
                  (uid, place, time.time(), time.time()), mark_dirty=False)
        if known and place not in {k["place"] for k in known}:
            where = f"ממדינה חדשה ({place[3:]})" if place.startswith("cc:") else "מרשת חדשה"
            text = f"🔐 כניסה לחשבון שלך {where}. אם זה לא את/ה, היכנסו ל'האזור שלי' ובחרו 'יציאה מכל המכשירים'."
            try:
                await self.hub.notifs.send(uid, "system", text, force=True)
            except Exception:  # noqa: BLE001
                pass

    def trial_blocked(self, uid: int) -> bool:
        """dup_account_guard: 3+ new accounts from the same network in a week -> no trial bonus for the newest ones (admins are told once)."""
        if not on("dup_account_guard"):
            return False
        r = self.db.one("SELECT net FROM net_seen WHERE user_id=? ORDER BY ts LIMIT 1", (uid,))
        if not r:
            return False
        rows = self.db.q("SELECT n.user_id FROM net_seen n JOIN users u ON u.id=n.user_id WHERE n.net=? AND u.first_seen>? ORDER BY u.first_seen",
                         (r["net"], time.time() - 7 * 86400))
        ids = [x["user_id"] for x in rows]
        if len(ids) >= 3 and uid in ids[2:]:
            key = f"sec:dup_warned:{r['net']}"
            if not self.db.meta_get(key, ""):
                self.db.meta_set(key, "1")
                self.hub._spawn(self.hub.notify_admins(f"🕵️ {len(ids)} חשבונות חדשים מאותה רשת בשבוע האחרון ({', '.join(map(str, ids[:6]))}). "
                                                       "תקופת הניסיון לא ניתנה לחשבונות האחרונים."))
            return True
        return False

    # ================================================================ the panel: admin_2step, admin_action_confirm, two_admin_approval, csrf
    def admin_gate(self, uid: int, method: str, path: str, headers) -> tuple[int, str] | None:
        """Called by every admin request. -> (status, message) to refuse, or None."""
        if on("admin_allowlist"):
            allow = {int(x) for x in re.findall(r"\d+", self.db.meta_get("sec:admin_allow", "") or "")}
            if uid not in self.hub.s.admin_ids and uid not in allow:
                return 403, "הכניסה לפאנל רק למנהלים שברשימה המאושרת."
        if method in ("GET", "HEAD", "OPTIONS"):
            return None
        h = {k.lower(): v for k, v in (headers or {}).items()}
        # csrf_admin: a request another site could forge carries none of these. The app's own headers (Telegram's
        # initData, a Bearer token) can't be sent cross-site without a CORS preflight, so they count as proof too
        # (2.31.0: the switch is on by default, and no screen of the app may break because of it).
        if on("csrf_admin") and h.get("x-requested-with", "").lower() != "hub" and not h.get("x-init-data") \
                and not h.get("authorization", "").lower().startswith("bearer "):
            return 403, "הבקשה לא הגיעה מהפאנל (הגנת CSRF)."
        danger = path.startswith(DANGEROUS)
        if on("admin_2step") and danger and h.get("x-confirm", "").lower() != "yes":
            return 428, "פעולה רגישה: צריך לאשר אותה."
        if on("two_admin_approval") and path.startswith(TWO_ADMIN) and len(self.hub.s.admin_ids) >= 2:
            p = self.db.one("SELECT * FROM pending_actions WHERE path=? AND by_uid=? AND approved_by!=0 AND approved_by!=? AND used=0 AND ts>?",
                            (path, uid, uid, time.time() - 900))
            if p:
                self.db.x("UPDATE pending_actions SET used=1 WHERE id=?", (p["id"],))
            else:
                old = self.db.one("SELECT id FROM pending_actions WHERE path=? AND by_uid=? AND approved_by=0 AND ts>?", (path, uid, time.time() - 900))
                pid = old["id"] if old else self.db.x("INSERT INTO pending_actions(path,by_uid,ts) VALUES(?,?,?)", (path, uid, time.time()))
                if not old:
                    others = [a for a in self.hub.s.admin_ids if a != uid]
                    name = self.hub.community.display(uid)
                    for a in others:
                        self.hub._spawn(self.hub.tg.send_message(a, f"🔐 {name} מבקש לבצע פעולה רגישה: {path}\nצריך אישור של מנהל נוסף.",
                                                                 reply_markup={"inline_keyboard": [[{"text": "✅ לאשר", "callback_data": f"sx:ok:{pid}"},
                                                                                                    {"text": "❌ לסרב", "callback_data": f"sx:no:{pid}"}]]}))
                return 409, "הפעולה ממתינה לאישור של מנהל נוסף (נשלחה אליו הודעה). אחרי האישור נסו שוב תוך 15 דקות."
        if on("admin_action_confirm") and danger:
            name = self.hub.community.display(uid)
            self.hub._spawn(self.hub.notify_admins(f"🔔 {name} ביצע פעולה רגישה: {method} {path}"))
        return None

    def approve(self, pid: int, by: int, ok: bool) -> str:
        p = self.db.one("SELECT * FROM pending_actions WHERE id=?", (pid,))
        if not p or p["used"]:
            return "הבקשה כבר לא פעילה"
        if p["by_uid"] == by:
            return "אי אפשר לאשר בקשה של עצמך"
        if not ok:
            self.db.x("UPDATE pending_actions SET used=1 WHERE id=?", (pid,))
            self.hub._spawn(self.hub.tg.send_message(p["by_uid"], f"❌ הבקשה לפעולה {p['path']} סורבה."))
            return "סורב"
        self.db.x("UPDATE pending_actions SET approved_by=? WHERE id=?", (by, pid))
        self.hub._spawn(self.hub.tg.send_message(p["by_uid"], f"✅ מנהל נוסף אישר את {p['path']}. אפשר לבצע עכשיו (15 דקות)."))
        return "אושר"

    @staticmethod
    def short_id(uid) -> str:
        """hide_user_ids: 123456789 -> …6789 (in the panel's lists)."""
        s = str(uid)
        return "…" + s[-4:] if len(s) > 5 else s

    # ================================================================ content: age_gate, content_report, takedowns, terms
    def age_needed(self, uid: int, mid: int) -> bool:
        if not on("age_gate") or self.hub.is_admin(uid):
            return False
        r = self.db.one("SELECT age FROM movies WHERE id=?", (mid,))
        if not r or "age" not in r.keys() or (r["age"] or 0) < 18:
            return False
        u = self.db.one("SELECT age_ok FROM users WHERE id=?", (uid,))
        return not (u and u["age_ok"])

    def age_confirm(self, uid: int) -> None:
        self.hub.community.seen(uid)
        self.db.x("UPDATE users SET age_ok=1 WHERE id=?", (uid,))

    def report(self, uid: int, kind: str, ref: int, reason: str, note: str = "") -> int:
        if not on("content_report"):
            raise ValueError("התכונה כבויה כרגע")
        if kind not in ("movie", "comment", "song", "playlist", "user"):
            raise ValueError("סוג לא מוכר")
        if reason not in REPORT_REASONS:
            raise ValueError("בחרו סיבה")
        if self.db.one("SELECT 1 FROM content_reports WHERE user_id=? AND kind=? AND ref=? AND status='open'", (uid, kind, ref)):
            raise ValueError("כבר דיווחת על זה. תודה!")
        rid = self.db.x("INSERT INTO content_reports(user_id,kind,ref,reason,note,ts) VALUES(?,?,?,?,?,?)",
                        (uid, kind, ref, reason, clean_text(note)[:500], time.time()))
        self.hub._spawn(self.hub.notify_admins(f"🚩 דיווח על תוכן ({REPORT_REASONS[reason]}): {kind} #{ref}" + (f"\n{note[:200]}" if note else "")))
        return rid

    def reports(self, status: str = "open") -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM content_reports WHERE status=? ORDER BY ts DESC LIMIT 200", (status,)):
            d = dict(r, reason_he=REPORT_REASONS.get(r["reason"], r["reason"]), who=self.hub.community.display(r["user_id"]))
            if r["kind"] == "movie":
                m = self.db.one("SELECT title FROM movies WHERE id=?", (r["ref"],))
                d["title"] = m["title"] if m else f"#{r['ref']}"
            elif r["kind"] == "song":
                m = self.db.one("SELECT title, artist FROM music_tracks WHERE id=?", (r["ref"],))
                d["title"] = f"{m['title']} · {m['artist']}" if m else f"#{r['ref']}"
            elif r["kind"] == "comment":
                m = self.db.one("SELECT text FROM movie_comments WHERE id=?", (r["ref"],)) if self._has("movie_comments") else None
                d["title"] = (m["text"][:100] if m else f"#{r['ref']}")
            out.append(d)
        return out

    def resolve_report(self, rid: int, action: str, by: int) -> None:
        r = self.db.one("SELECT * FROM content_reports WHERE id=?", (rid,))
        if not r:
            raise ValueError("לא נמצא")
        if action == "hide":
            if r["kind"] == "movie":
                self.hub.movies.hide(r["ref"], True)
            elif r["kind"] == "comment" and self._has("movie_comments"):
                self.db.x("UPDATE movie_comments SET hidden=1 WHERE id=?", (r["ref"],))
        self.db.x("UPDATE content_reports SET status=? WHERE kind=? AND ref=? AND status='open'",
                  ("removed" if action == "hide" else "dismissed", r["kind"], r["ref"]))
        self.hub.admin.audit(by, f"content_report {action}", f"{r['kind']} #{r['ref']}")

    def takedown(self, name: str, email: str, work: str, target: str, claim: str) -> dict:
        if not on("takedown_requests"):
            raise ValueError("התכונה כבויה כרגע")
        name, email, work, target, claim = (clean_text(x or "").strip() for x in (name, email, work, target, claim))
        if len(name) < 2 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(work) < 2 or len(claim) < 10:
            raise ValueError("מלאו שם, אימייל תקין, היצירה ותיאור הבקשה")
        mid = 0
        m = re.search(r"(?:#m=|/movies/|movie[_:]?|^)(\d{1,9})\b", target)
        if m and self.db.one("SELECT 1 FROM movies WHERE id=?", (int(m.group(1)),)):
            mid = int(m.group(1))
            self.hub.movies.hide(mid, True)                                    # hidden right away, until the admin decides
        tid = self.db.x("INSERT INTO takedowns(name,email,work,target,movie_id,claim,ts) VALUES(?,?,?,?,?,?,?)",
                        (name[:120], email[:160], work[:300], target[:300], mid, claim[:3000], time.time()))
        self.hub._spawn(self.hub.notify_admins(f"⚖️ בקשת הסרה #{tid}: {work[:80]}" + (f" (כותר #{mid} הוסתר עד החלטה)" if mid else "")))
        return {"id": tid, "hidden": bool(mid)}

    def takedowns(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM takedowns ORDER BY status='open' DESC, ts DESC LIMIT 200")]

    def decide_takedown(self, tid: int, accept: bool, note: str, by: int) -> None:
        r = self.db.one("SELECT * FROM takedowns WHERE id=?", (tid,))
        if not r:
            raise ValueError("לא נמצא")
        if r["movie_id"]:
            self.hub.movies.hide(r["movie_id"], accept)                       # refused -> the title is back
        self.db.x("UPDATE takedowns SET status=?, decision=?, decided_by=?, decided_at=? WHERE id=?",
                  ("removed" if accept else "rejected", note[:500], by, time.time(), tid))
        self.hub.admin.audit(by, f"takedown {'accept' if accept else 'reject'}", f"#{tid} {r['work'][:80]}")

    def needs_consent(self, uid: int) -> bool:
        if not on("terms_privacy_pages") or self.hub.is_admin(uid):
            return False
        r = self.db.one("SELECT consent_at FROM users WHERE id=?", (uid,))
        return not (r and r["consent_at"])

    def consent(self, uid: int) -> None:
        self.hub.community.seen(uid)
        self.db.x("UPDATE users SET consent_at=? WHERE id=?", (time.time(), uid))

    # ================================================================ files: safe_downloads, block_executables, audit_download_urls
    @staticmethod
    def bad_name(name: str) -> bool:
        n = (name or "").lower().split("?")[0].split("#")[0]
        return n.endswith(BAD_EXT)

    def check_download(self, uid: int, url: str, kind: str = "download") -> None:
        if on("safe_downloads"):
            from urllib.parse import urlparse
            path = urlparse(url).path
            if self.bad_name(path):
                raise ValueError("🛡 הקישור מוביל לקובץ הרצה (exe / bat / apk זר…). הבוט לא מוריד קבצים כאלה.")
        if on("audit_download_urls"):
            self.db.x("INSERT INTO dl_log(user_id,url,kind,ts) VALUES(?,?,?,?)", (uid, url[:500], kind, time.time()), mark_dirty=False)
            self.db.x("DELETE FROM dl_log WHERE ts<?", (time.time() - 90 * 86400,), mark_dirty=False)

    def dl_log(self, q: str = "", limit: int = 200) -> list[dict]:
        rows = self.db.q("SELECT * FROM dl_log" + (" WHERE url LIKE ? OR CAST(user_id AS TEXT)=?" if q else "") + " ORDER BY id DESC LIMIT ?",
                         ((f"%{q}%", q, limit) if q else (limit,)))
        return [dict(r, who=self.hub.community.display(r["user_id"])) for r in rows]

    def blocked_file(self, name: str, mime: str = "") -> bool:
        if not on("block_executables"):
            return False
        return self.bad_name(name) or (name or "").lower().endswith(".apk") or mime in ("application/x-msdownload", "application/x-ms-installer",
                                                                                         "application/vnd.android.package-archive")

    # ================================================================ privacy: forget me, my data
    def user_tables(self) -> list[str]:
        out = []
        for r in self.db.q("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts%'"):
            cols = {c["name"] for c in self.db.q(f'PRAGMA table_info("{r["name"]}")')}
            if "user_id" in cols:
                out.append(r["name"])
        return out

    KEEP = {"blocked_users", "admin_audit", "user_perms", "user_quota", "broadcasts", "content_reports", "pending_actions", "login_attempts",
            "dl_log", "sessions", "app_logins", "files", "otp"}

    def forget(self, uid: int) -> dict:
        """privacy_forget_me: everything personal is deleted; the account itself (and what protects others, like blocks and reports) stays."""
        done = {}
        with self.db._lock:
            for t in self.user_tables():
                if t in self.KEEP:
                    continue
                n = self.db.conn.execute(f'DELETE FROM "{t}" WHERE user_id=?', (uid,)).rowcount
                if n:
                    done[t] = n
            self.db.conn.commit()
        self.db.x("UPDATE users SET name='', username='', admin_note='' WHERE id=?", (uid,)) if self._col("users", "admin_note") else None
        return done

    def export(self, uid: int) -> dict:
        """data_export_user: every row that is about this user, in one file."""
        out: dict = {"user_id": uid, "exported": time.strftime("%Y-%m-%d %H:%M:%S")}
        u = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        if u:
            out["account"] = {k: u[k] for k in u.keys() if k not in ("admin_note",)}
        for t in self.user_tables():
            if t in ("login_attempts", "pending_actions"):
                continue
            rows = self.db.q(f'SELECT * FROM "{t}" WHERE user_id=? LIMIT 5000', (uid,))
            if rows:
                out[t] = [{k: (r[k] if k not in ("key_enc", "token", "tid") else "***") for k in r.keys()} for r in rows]
        return out

    # ================================================================ audits
    def secrets_audit(self) -> list[dict]:
        s = self.hub.s
        out = []

        def add(level, name, detail):
            out.append({"level": level, "name": name, "detail": detail})
        sk = s.secret_key or ""
        if sk in ("", "dev-secret-change-me", "change-me", "secret") or len(sk) < 24:
            add("bad", "SECRET_KEY", "חלש או ברירת מחדל: אפשר לזייף כניסות. הגדירו מחרוזת אקראית של 32+ תווים.")
        else:
            add("ok", "SECRET_KEY", f"{len(sk)} תווים")
        add("ok" if re.fullmatch(r"\d{6,}:[\w-]{30,}", s.bot_token or "") else "bad", "BOT_TOKEN", "בפורמט תקין" if s.bot_token else "חסר")
        add("ok" if s.admin_ids else "bad", "ADMIN_IDS", f"{len(s.admin_ids)} מנהלים" if s.admin_ids else "אין מנהל")
        cors = list(getattr(s, "cors_origins", []) or [])
        add("warn" if "*" in cors else "ok", "CORS_ORIGINS", "פתוח לכל אתר (*) - הדליקו cors_tighten או הגדירו את הכתובת הציבורית" if "*" in cors else ", ".join(cors)[:80])
        add("ok" if (s.public_url or "").startswith("https://") or not s.public_url else "warn", "PUBLIC_URL",
            s.public_url or "אין (מצב polling)")
        add("warn" if getattr(s, "allow_public", False) else "ok", "ALLOW_PUBLIC", "כל אחד יכול להשתמש בבוט" if getattr(s, "allow_public", False) else "רק משתמשים מורשים")
        # encrypt_secrets_db: every stored secret is encrypted with SECRET_KEY
        from .security import decrypt
        enc_ok, bad = 0, []
        for r in self.db.q("SELECT k, v FROM meta WHERE (k LIKE 'gh_token:%' OR k IN ('selfsync_token','tmdb_key_enc','tg_user_session_enc','tg_api_enc')) AND v!=''"):
            try:
                decrypt(s.secret_key, r["v"])
                enc_ok += 1
            except Exception:  # noqa: BLE001
                bad.append(r["k"])
        for r in self.db.q("SELECT id, key_enc FROM api_keys"):
            try:
                decrypt(s.secret_key, r["key_enc"])
                enc_ok += 1
            except Exception:  # noqa: BLE001
                bad.append(f"api_key #{r['id']}")
        add("bad" if bad else "ok", "סודות שמורים במסד", f"{enc_ok} מוצפנים" + (f"; לא נפתחים (מפתח אחר?): {', '.join(bad[:5])}" if bad else ""))
        plain = [r["k"] for r in self.db.q("SELECT k, v FROM meta") if re.search(r"token|secret|session|password|apikey|api_key", r["k"], re.I)
                 and r["v"] and not r["v"].startswith("gAAAA") and not r["k"].startswith(("sec:", "seed", "feat", "perf:"))
                 and len(r["v"]) > 20 and not r["v"].strip().startswith(("{", "["))]
        add("warn" if plain else "ok", "ערכים שנראים כמו סוד לא מוצפן", ", ".join(plain[:6]) if plain else "אין")
        return out

    async def vuln_scan(self) -> dict:
        """dep_vuln_scan: pip-audit (when installed) on the bot's requirements."""
        req = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "requirements.txt")
        try:
            p = await asyncio.create_subprocess_exec(sys.executable, "-m", "pip_audit", "-r", req, "-f", "json", "--progress-spinner", "off",
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            so, se = await asyncio.wait_for(p.communicate(), 240)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
        txt = so.decode("utf-8", "replace")
        if "No module named pip_audit" in se.decode("utf-8", "replace"):
            return {"ok": False, "error": "pip-audit לא מותקן בשרת. להתקנה: pip install pip-audit"}
        try:
            data = json.loads(txt or "{}")
        except ValueError:
            return {"ok": False, "error": (se.decode("utf-8", "replace") or txt)[-300:]}
        vulns = []
        for d in data.get("dependencies", data if isinstance(data, list) else []):
            for v in d.get("vulns", []):
                vulns.append({"name": d.get("name"), "version": d.get("version"), "id": v.get("id"), "fix": ", ".join(v.get("fix_versions") or [])})
        return {"ok": True, "vulns": vulns}

    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE name=?", (t,)))

    def _col(self, t: str, c: str) -> bool:
        return c in {r["name"] for r in self.db.q(f'PRAGMA table_info("{t}")')}


def new_error_id() -> str:
    return secrets.token_hex(3)
