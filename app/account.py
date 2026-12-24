"""Wave 6, part D (2.16.0): users and profiles.

multi_profiles, profile_avatar, profile_pin, prefs_cloud_sync, display_name, membership_status, quota_meter, activity_feed,
export_my_lists, import_lists, delete_account, link_devices, logout_all, genre_prefs, content_lang_pref, user_quiet_hours,
sync_tg_profile, whoami_card. Every idea is behind its own switch (features.on).
"""
from __future__ import annotations

import contextvars
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from datetime import datetime

from . import features

on = features.on
PROFILE: contextvars.ContextVar = contextvars.ContextVar("profile", default=None)

AVATARS = ["🦊", "🐼", "🐯", "🦁", "🐸", "🐙", "🦄", "🐧", "🐨", "🐵", "🦖", "🐳", "🌻", "⭐", "🚀", "⚽", "🎸", "🎮"]
SYNC_KEYS = ("ux_prefs", "ux_design", "mx_audio")
USER_COLS = {"nickname": "TEXT NOT NULL DEFAULT ''", "avatar": "TEXT NOT NULL DEFAULT ''", "gender": "TEXT NOT NULL DEFAULT ''",
             "plan": "TEXT NOT NULL DEFAULT ''", "plan_until": "REAL NOT NULL DEFAULT 0", "tok_after": "REAL NOT NULL DEFAULT 0",
             "genres": "TEXT NOT NULL DEFAULT ''", "lang_pref": "TEXT NOT NULL DEFAULT ''", "quiet": "TEXT NOT NULL DEFAULT ''",
             "photo_id": "TEXT NOT NULL DEFAULT ''", "photo_ts": "REAL NOT NULL DEFAULT 0"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, name TEXT NOT NULL,
  avatar TEXT NOT NULL DEFAULT '', kids TEXT NOT NULL DEFAULT '', pin TEXT NOT NULL DEFAULT '', ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS prefs_sync(user_id INTEGER PRIMARY KEY, data TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS link_codes(code TEXT PRIMARY KEY, user_id INTEGER NOT NULL, exp REAL NOT NULL);
"""
NAME_RX = re.compile(r"https?://|t\.me/|@\w{4,}", re.I)


def _pin_hash(pin: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 60000).hex()


def _pin_ok(pin: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(_pin_hash(pin, salt), stored)


class Account:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            c = self.db.conn
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
            for col, ddl in USER_COLS.items():
                if col not in have:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            c.commit()
        self._touch: dict[int, float] = {}

    # ================================================================ the row of the user
    def u(self, uid: int) -> dict:
        r = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        if not r:
            self.hub.community.seen(uid)
            r = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        return dict(r)

    def _set(self, uid: int, **kw) -> None:
        self.u(uid)
        cols = ", ".join(f"{k}=?" for k in kw)
        self.db.x(f"UPDATE users SET {cols} WHERE id=?", (*kw.values(), uid))

    def touch(self, uid: int) -> None:
        """the apps count as being seen too (at most once in 5 minutes)."""
        if time.time() - self._touch.get(uid, 0) > 300:
            self._touch[uid] = time.time()
            self.hub.community.seen(uid)

    # ================================================================ display_name, profile_avatar, gender (system_msgs_he)
    def set_name(self, uid: int, name: str) -> str:
        if not on("display_name"):
            raise ValueError("התכונה כבויה כרגע")
        from .sec import clean_text                       # sanitize_free_text (wave 8)
        name = clean_text(" ".join(str(name).split()))
        if name and (len(name) < 2 or len(name) > 30 or NAME_RX.search(name)):
            raise ValueError("שם בין 2 ל-30 תווים, בלי קישורים")
        self._set(uid, nickname=name)
        return name

    def set_avatar(self, uid: int, avatar: str) -> str:
        if not on("profile_avatar"):
            raise ValueError("התכונה כבויה כרגע")
        if avatar and avatar not in AVATARS and avatar != "photo":
            raise ValueError("אווטאר לא מוכר")
        self._set(uid, avatar=avatar)
        return avatar

    def set_gender(self, uid: int, g: str) -> str:
        if g not in ("", "m", "f"):
            raise ValueError("בחירה לא מוכרת")
        self._set(uid, gender=g)
        return g

    def he(self, uid: int, text: str) -> str:
        """system_msgs_he: "{תקבל|תקבלי}" -> by the user's choice (or the neutral "תקבלו" form when there is none)."""
        g = self.u(uid).get("gender", "") if on("system_msgs_he") else ""

        def pick(m):
            parts = m.group(1).split("|")
            if g == "m":
                return parts[0]
            if g == "f":
                return parts[1]
            if len(parts) > 2:
                return parts[2]
            a, b = parts[0], parts[1]
            return f"{a}/{b[len(a):]}" if b.startswith(a) else f"{a}/{b}"
        return re.sub(r"\{([^{}|]+(?:\|[^{}|]*)+)\}", pick, text)

    # ================================================================ multi_profiles, profile_pin
    def profiles(self, uid: int) -> list[dict]:
        return [{"id": r["id"], "name": r["name"], "avatar": r["avatar"], "kids": r["kids"], "pin": bool(r["pin"])}
                for r in self.db.q("SELECT * FROM profiles WHERE user_id=? ORDER BY id", (uid,))]

    def add_profile(self, uid: int, name: str, avatar: str = "", kids: str = "") -> int:
        if not on("multi_profiles"):
            raise ValueError("התכונה כבויה כרגע")
        name = " ".join(str(name).split())[:24]
        if len(name) < 1:
            raise ValueError("צריך שם לפרופיל")
        if len(self.profiles(uid)) >= 6:
            raise ValueError("עד 6 פרופילים")
        if kids not in ("", "0-4", "5-8", "9-12", "on"):
            raise ValueError("גיל לא מוכר")
        return self.db.x("INSERT INTO profiles(user_id,name,avatar,kids,ts) VALUES(?,?,?,?,?)",
                         (uid, name, avatar if avatar in AVATARS else "", kids, time.time()))

    def edit_profile(self, uid: int, pid: int, name: str | None = None, avatar: str | None = None, kids: str | None = None,
                     pin: str | None = None, old_pin: str = "") -> None:
        r = self.db.one("SELECT * FROM profiles WHERE id=? AND user_id=?", (pid, uid))
        if not r:
            raise ValueError("הפרופיל לא נמצא")
        if r["pin"] and not _pin_ok(old_pin, r["pin"]) and (pin is not None or kids is not None):
            raise ValueError("קוד ה-PIN שגוי")
        ch = {}
        if name is not None:
            ch["name"] = " ".join(name.split())[:24] or r["name"]
        if avatar is not None:
            ch["avatar"] = avatar if avatar in AVATARS else ""
        if kids is not None:
            ch["kids"] = kids if kids in ("", "0-4", "5-8", "9-12", "on") else r["kids"]
        if pin is not None:
            if pin and not on("profile_pin"):
                raise ValueError("התכונה כבויה כרגע")
            if pin and not re.fullmatch(r"\d{4,8}", pin):
                raise ValueError("PIN של 4 עד 8 ספרות")
            ch["pin"] = _pin_hash(pin) if pin else ""
        if ch:
            self.db.x(f"UPDATE profiles SET {', '.join(f'{k}=?' for k in ch)} WHERE id=?", (*ch.values(), pid))

    def delete_profile(self, uid: int, pid: int, pin: str = "") -> None:
        r = self.db.one("SELECT pin FROM profiles WHERE id=? AND user_id=?", (pid, uid))
        if r and r["pin"] and not _pin_ok(pin, r["pin"]):
            raise ValueError("קוד ה-PIN שגוי")
        self.db.x("DELETE FROM profiles WHERE id=? AND user_id=?", (pid, uid))

    def sig(self, uid: int, pid: int) -> str:
        return hmac.new(("profile:" + self.hub.s.secret_key).encode(), f"{uid}:{pid}".encode(), hashlib.sha256).hexdigest()[:20]

    def enter(self, uid: int, pid: int, pin: str = "") -> str:
        """-> the value for the X-Profile header ("id.sig"). A profile with a PIN needs it."""
        r = self.db.one("SELECT * FROM profiles WHERE id=? AND user_id=?", (pid, uid))
        if not r:
            raise ValueError("הפרופיל לא נמצא")
        if r["pin"] and on("profile_pin") and not _pin_ok(pin, r["pin"]):
            raise ValueError("קוד ה-PIN שגוי")
        return f"{pid}.{self.sig(uid, pid)}"

    def bind(self, uid: int, header: str | None):
        """The request's profile (from the X-Profile header), or None. Sets PROFILE for this request."""
        if not header or not on("multi_profiles"):
            PROFILE.set(None)
            return None
        pid, _, sg = header.partition(".")
        if not pid.isdigit() or not hmac.compare_digest(sg, self.sig(uid, int(pid))):
            PROFILE.set(None)
            return None
        r = self.db.one("SELECT * FROM profiles WHERE id=? AND user_id=?", (int(pid), uid))
        PROFILE.set(dict(r) if r else None)
        return PROFILE.get()

    @staticmethod
    def kids_band() -> str | None:
        """the active profile's kids band ("" = an adult profile, None = no profile)."""
        p = PROFILE.get()
        return None if p is None else p["kids"]

    # ================================================================ membership_status, quota_meter
    def membership(self, uid: int) -> dict:
        u = self.u(uid)
        if self.hub.is_admin(uid):
            return {"plan": "מנהל", "until": 0}
        plan = u["plan"] if u["plan"] and (not u["plan_until"] or u["plan_until"] > time.time()) else ""
        return {"plan": plan or "רגיל", "until": u["plan_until"] if plan else 0}

    def set_plan(self, uid: int, plan: str, days: int = 0) -> dict:
        plan = " ".join(plan.split())[:20]
        self._set(uid, plan=plan, plan_until=time.time() + days * 86400 if days else 0)
        return self.membership(uid)

    def quota(self, uid: int) -> dict:
        out = {}
        if on("daily_dl_limit") and not self.hub.is_admin(uid):
            limit = int(features.cfg("daily_dl_limit", "limit", 5) or 0) + self.hub.community.quota_bonus(uid)
            used = int(self.db.meta_get(f"dlcount:{uid}:{features.today()}", "0") or 0)
            if limit:
                out["downloads"] = {"used": used, "limit": limit}
        try:
            a = self.hub.music.access(uid)
            if a.get("quota"):
                out["songs"] = {"used": a["used"], "limit": a["quota"]}
        except Exception:  # noqa: BLE001
            pass
        return out

    # ================================================================ activity_feed
    def activity(self, uid: int, limit: int = 40) -> list[dict]:
        ev: list[dict] = []
        q = lambda sql: self.db.q(sql, (uid, limit)) if self._has(sql.split("FROM ")[1].split()[0]) else []  # noqa: E731
        for r in q("SELECT s.ts, m.title, m.id FROM sent_log s JOIN movies m ON m.id=s.movie_id WHERE s.user_id=? ORDER BY s.ts DESC LIMIT ?"):
            ev.append({"ts": r["ts"], "icon": "🎬", "text": f"קיבלת את {r['title']}", "link": f"movies.html#m={r['id']}"})
        for r in q("SELECT p.ts, t.title, t.artist, t.id FROM music_plays p JOIN music_tracks t ON t.id=p.track_id WHERE p.user_id=? ORDER BY p.ts DESC LIMIT ?"):
            ev.append({"ts": r["ts"], "icon": "🎵", "text": f"שמעת את {r['title']} · {r['artist']}", "link": f"music.html#t={r['id']}"})
        for r in q("SELECT b.ts, b.badge FROM badges b WHERE b.user_id=? ORDER BY b.ts DESC LIMIT ?"):
            from .community import BADGES
            ev.append({"ts": r["ts"], "icon": "🏅", "text": f"תג חדש: {BADGES.get(r['badge'], (r['badge'],))[0]}", "link": ""})
        for r in q("SELECT r.ts, r.query, r.status FROM movie_requests r WHERE r.user_id=? ORDER BY r.ts DESC LIMIT ?"):
            ev.append({"ts": r["ts"], "icon": "🙋", "text": f"ביקשת את {r['query']}" + (" (נכנס!)" if r["status"] == "done" else ""), "link": ""})
        ev.sort(key=lambda e: -e["ts"])
        return ev[:limit]

    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)))

    # ================================================================ export_my_lists, import_lists
    def export_lists(self, uid: int, fmt: str = "json") -> tuple[str, bytes]:
        mylist = [dict(r) for r in self.db.q("SELECT m.id, m.title, m.title_en, m.year, m.type FROM user_marks u JOIN movies m ON m.id=u.movie_id "
                                             "WHERE u.user_id=? AND u.kind='list' ORDER BY u.ts DESC", (uid,))] if self._has("user_marks") else []
        liked = [dict(r) for r in self.db.q("SELECT t.title, t.artist FROM music_likes l JOIN music_tracks t ON t.id=l.track_id WHERE l.user_id=?",
                                            (uid,))] if self._has("music_likes") else []
        pls = []
        if self._has("music_playlists"):
            for p in self.db.q("SELECT id, name FROM music_playlists WHERE user_id=?", (uid,)):
                items = [dict(r) for r in self.db.q("SELECT t.title, t.artist FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id "
                                                    "WHERE i.playlist_id=? ORDER BY i.pos", (p["id"],))]
                pls.append({"name": p["name"], "songs": items})
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["list", "title", "title_en / artist", "year", "type"])
            for m in mylist:
                w.writerow(["my_list", m["title"], m["title_en"] or "", m["year"] or "", m["type"]])
            for s in liked:
                w.writerow(["liked_songs", s["title"], s["artist"], "", "song"])
            for p in pls:
                for s in p["songs"]:
                    w.writerow([f"playlist:{p['name']}", s["title"], s["artist"], "", "song"])
            return "my_lists.csv", ("﻿" + buf.getvalue()).encode("utf-8")
        data = {"exported": datetime.now().isoformat(timespec="seconds"), "my_list": mylist, "liked_songs": liked, "playlists": pls}
        return "my_lists.json", json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")

    def import_lists(self, uid: int, text: str) -> dict:
        """JSON from export_my_lists, a CSV with a title column, or one title per line -> "my list" (matched by name)."""
        if not on("import_lists"):
            raise ValueError("התכונה כבויה כרגע")
        titles: list[str] = []
        t = (text or "").lstrip("﻿").strip()
        if not t:
            raise ValueError("הקובץ ריק")
        try:
            d = json.loads(t)
            items = d.get("my_list", []) if isinstance(d, dict) else d
            for it in items:
                titles.append(it.get("title_en") or it.get("title") if isinstance(it, dict) else str(it))
        except (ValueError, AttributeError):
            rows = list(csv.reader(io.StringIO(t)))
            head = [c.strip().lower() for c in rows[0]] if rows else []
            col = head.index("title") if "title" in head else (head.index("שם") if "שם" in head else -1)
            body = rows[1:] if col >= 0 else rows
            for r in body:
                if r:
                    titles.append(r[col] if col >= 0 and col < len(r) else r[0])
        titles = [" ".join(x.split())[:100] for x in titles if x and x.strip()][:300]
        found, missing = [], []
        for name in titles:
            hit = self.hub.movies.search(name, 1)
            if hit:
                self.db.x("INSERT OR IGNORE INTO user_marks(user_id,movie_id,kind,ts) VALUES(?,?,?,?)", (uid, hit[0]["id"], "list", time.time()))
                found.append(hit[0]["title"])
            else:
                missing.append(name)
        return {"added": len(found), "found": found[:50], "missing": missing[:50]}

    # ================================================================ delete_account
    def delete_account(self, uid: int) -> dict:
        if not on("delete_account"):
            raise ValueError("התכונה כבויה כרגע")
        if self.hub.is_admin(uid):
            raise ValueError("אי אפשר למחוק חשבון של מנהל")
        n = 0
        with self.db._lock:
            c = self.db.conn
            for t in [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'")]:
                cols = {r["name"] for r in c.execute(f"PRAGMA table_info({t})")}
                for col in ("user_id", "owner", "host"):
                    if col in cols:
                        n += c.execute(f"DELETE FROM {t} WHERE {col}=?", (uid,)).rowcount
                if t == "users":
                    n += c.execute("DELETE FROM users WHERE id=?", (uid,)).rowcount
                    c.execute("UPDATE users SET ref_by=0 WHERE ref_by=?", (uid,))
            n += c.execute("DELETE FROM meta WHERE k LIKE ? OR k LIKE ?", (f"%:{uid}", f"%:{uid}:%")).rowcount
            c.commit()
        return {"deleted": n}

    # ================================================================ link_devices, logout_all
    def link_code(self, uid: int) -> dict:
        if not on("link_devices"):
            raise ValueError("התכונה כבויה כרגע")
        self.db.x("DELETE FROM link_codes WHERE exp<? OR user_id=?", (time.time(), uid))
        code = f"{secrets.randbelow(10**6):06d}"
        self.db.x("INSERT OR REPLACE INTO link_codes(code,user_id,exp) VALUES(?,?,?)", (code, uid, time.time() + 300))
        return {"code": code, "expires": 300}

    def redeem(self, code: str) -> int:
        code = re.sub(r"\D", "", code or "")
        r = self.db.one("SELECT * FROM link_codes WHERE code=?", (code,))
        if not r or r["exp"] < time.time():
            raise ValueError("הקוד שגוי או שפג תוקפו")
        self.db.x("DELETE FROM link_codes WHERE code=?", (code,))
        return r["user_id"]

    def logout_all(self, uid: int) -> None:
        if not on("logout_all"):
            raise ValueError("התכונה כבויה כרגע")
        self._set(uid, tok_after=time.time())

    def token_ok(self, uid: int, iat: int) -> bool:
        if not on("logout_all"):
            return True
        r = self.db.one("SELECT tok_after FROM users WHERE id=?", (uid,))
        return not r or not r["tok_after"] or iat >= r["tok_after"]

    # ================================================================ prefs_cloud_sync
    def prefs_get(self, uid: int) -> dict:
        r = self.db.one("SELECT data, ts FROM prefs_sync WHERE user_id=?", (uid,))
        return {"data": json.loads(r["data"]) if r else {}, "ts": r["ts"] if r else 0}

    def prefs_put(self, uid: int, data: dict, ts: float) -> dict:
        if not on("prefs_cloud_sync"):
            raise ValueError("התכונה כבויה כרגע")
        clean = {k: v for k, v in (data or {}).items() if k in SYNC_KEYS and isinstance(v, dict)}
        raw = json.dumps(clean, ensure_ascii=False)
        if len(raw) > 20000:
            raise ValueError("ההעדפות גדולות מדי")
        cur = self.prefs_get(uid)
        if cur["ts"] > ts:                      # an older device: the newer copy wins
            return cur
        self.db.x("INSERT OR REPLACE INTO prefs_sync(user_id,data,ts) VALUES(?,?,?)", (uid, raw, ts))
        return {"data": clean, "ts": ts}

    # ================================================================ genre_prefs, content_lang_pref, user_quiet_hours
    def set_genres(self, uid: int, ids: list[int]) -> list[int]:
        if not on("genre_prefs"):
            raise ValueError("התכונה כבויה כרגע")
        ids = list(dict.fromkeys(int(g) for g in ids if str(g).lstrip("-").isdigit()))   # 2.39.0: no ceiling on genres
        self._set(uid, genres=",".join(map(str, ids)))
        return ids

    def genres(self, uid: int) -> list[int]:
        return [int(g) for g in (self.u(uid).get("genres") or "").split(",") if g]

    def set_lang(self, uid: int, pref: str) -> str:
        if not on("content_lang_pref"):
            raise ValueError("התכונה כבויה כרגע")
        if pref not in ("", "dub", "sub"):
            raise ValueError("בחירה לא מוכרת")
        self._set(uid, lang_pref=pref)
        return pref

    def sort_sources(self, uid: int, item: dict) -> dict:
        """content_lang_pref: the files in the language the user prefers come first (inside each season / part)."""
        pref = self.u(uid).get("lang_pref") if on("content_lang_pref") else ""
        if not pref or not item or not item.get("sources"):
            return item
        fl = {r["id"]: (r["flags"] or "") for r in self.db.q("SELECT id, flags FROM movie_sources WHERE movie_id=?", (item["id"],))}
        want = {"dub": "dub", "sub": "sub"}[pref]
        item["sources"] = sorted(item["sources"], key=lambda s: (s.get("season") or 0, s.get("episode") or 0, s.get("part") or 0,
                                                                 0 if want in fl.get(s["id"], "").split(",") else 1))
        item["lang_pref"] = pref
        return item

    def set_quiet(self, uid: int, start: int | None, end: int | None) -> str:
        if not on("user_quiet_hours"):
            raise ValueError("התכונה כבויה כרגע")
        if start is None or end is None or start == end:
            self._set(uid, quiet="")
            return ""
        if not (0 <= start <= 23 and 0 <= end <= 23):
            raise ValueError("שעה בין 0 ל-23")
        self._set(uid, quiet=f"{start}-{end}")
        return f"{start}-{end}"

    def in_quiet(self, uid: int, now: datetime | None = None) -> bool:
        if not on("user_quiet_hours"):
            return False
        r = self.db.one("SELECT quiet FROM users WHERE id=?", (uid,))
        if not r or not r["quiet"]:
            return False
        from .community import now_il, quiet_now
        a, b = (int(x) for x in r["quiet"].split("-"))
        return quiet_now(now or now_il(), a, b)

    # ================================================================ sync_tg_profile, whoami_card
    async def sync_photo(self, uid: int) -> str:
        if not on("sync_tg_profile"):
            return ""
        u = self.u(uid)
        if time.time() - (u.get("photo_ts") or 0) < 86400:
            return u.get("photo_id") or ""
        fid = ""
        try:
            r = await self.hub.tg.call("getUserProfilePhotos", user_id=uid, limit=1)
            ph = (r or {}).get("photos") or []
            if ph and ph[0]:
                fid = ph[0][0]["file_id"]           # the smallest size: an avatar
        except Exception:  # noqa: BLE001 - privacy settings / no photo
            fid = ""
        self._set(uid, photo_id=fid, photo_ts=time.time())
        return fid

    def whoami(self, uid: int, surface: str = "", version: str = "") -> dict:
        u = self.u(uid)
        p = PROFILE.get()
        return {"id": uid, "name": self.hub.community.display(uid), "since": u["first_seen"], "version": version, "surface": surface,
                "profile": p["name"] if p else "", "admin": self.hub.is_admin(uid), "membership": self.membership(uid)["plan"]}

    def me(self, uid: int) -> dict:
        """everything of part D that the personal area shows (only the ideas that are on)."""
        u = self.u(uid)
        out: dict = {}
        if on("display_name"):
            out["nickname"] = u["nickname"]
        if on("profile_avatar"):
            out["avatar"], out["avatars"] = u["avatar"], AVATARS
        if on("system_msgs_he"):
            out["gender"] = u["gender"]
        if on("multi_profiles"):
            out["profiles"] = self.profiles(uid)
        if on("membership_status"):
            out["membership"] = self.membership(uid)
        if on("quota_meter"):
            out["quota"] = self.quota(uid)
        if on("genre_prefs"):
            out["genres"] = self.genres(uid)
        if on("content_lang_pref"):
            out["lang_pref"] = u["lang_pref"]
        if on("user_quiet_hours"):
            out["quiet"] = u["quiet"]
        if on("sync_tg_profile"):
            out["photo"] = bool(u["photo_id"])
        return out
