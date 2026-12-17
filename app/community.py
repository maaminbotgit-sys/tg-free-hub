"""Wave 6, part A (2.13.0): users, growth and community, social, notifications to the admins.

Every idea is behind its own switch (features.on). Nothing here changes behaviour while the switches are off,
except that users are counted (first / last seen) so that the ideas have history once they are turned on.

Growth:   invite_links, download_page, public_status_page, changelog_in_app, feedback_form, rating_prompt,
          leaderboard_inviters, welcome_back_msg, community_requests_vote, share_bot_button, telegram_channel_news,
          trial_period, referral_rewards
Social:   watch_together, friends_recs, public_lists, profile_card, badges, daily_streak, polls, group_bot_commands,
          quote_of_day, anonymous_feedback
Admins:   notify_new_user, notify_scan_done, notify_error_burst, notify_disk_low, notify_key_exhausted,
          notify_user_requests, notify_catalog_changes, quiet_hours, notify_digest_mode, notify_user_job_done
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import shutil
import time
from datetime import datetime, timedelta

from . import features

log = logging.getLogger("community")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
  name TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '', ref_by INTEGER NOT NULL DEFAULT 0,
  streak INTEGER NOT NULL DEFAULT 0, best_streak INTEGER NOT NULL DEFAULT 0, streak_day TEXT NOT NULL DEFAULT '',
  uses INTEGER NOT NULL DEFAULT 0, days INTEGER NOT NULL DEFAULT 0, rated INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'idea', status TEXT NOT NULL DEFAULT 'new', ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS badges(user_id INTEGER NOT NULL, badge TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(user_id, badge));
CREATE TABLE IF NOT EXISTS request_votes(request_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(request_id, user_id));
CREATE TABLE IF NOT EXISTS polls(id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT NOT NULL, options TEXT NOT NULL,
  ts REAL NOT NULL, closed INTEGER NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS poll_msgs(tg_poll TEXT PRIMARY KEY, poll_id INTEGER NOT NULL, user_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS poll_votes(poll_id INTEGER NOT NULL, user_id INTEGER NOT NULL, opt INTEGER NOT NULL,
  PRIMARY KEY(poll_id, user_id));
CREATE TABLE IF NOT EXISTS quote_subs(user_id INTEGER PRIMARY KEY, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS public_lists(token TEXT PRIMARY KEY, owner INTEGER NOT NULL, title TEXT NOT NULL,
  items TEXT NOT NULL, ts REAL NOT NULL, views INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS watch_invites(token TEXT PRIMARY KEY, movie_id INTEGER NOT NULL, host INTEGER NOT NULL,
  ts REAL NOT NULL, joined TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS admin_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, ts REAL NOT NULL);
"""

# badges: key -> (title, test on the stats)
BADGES = {
    "first_movie": ("🎬 הסרט הראשון", lambda s: s["movies"] >= 1),
    "movies_10": ("🍿 10 סרטים", lambda s: s["movies"] >= 10),
    "movies_100": ("🏆 100 סרטים", lambda s: s["movies"] >= 100),
    "first_song": ("🎵 השיר הראשון", lambda s: s["songs"] >= 1),
    "songs_100": ("🎧 100 השמעות", lambda s: s["songs"] >= 100),
    "streak_7": ("🔥 7 ימים ברצף", lambda s: s["best_streak"] >= 7),
    "streak_30": ("💎 30 ימים ברצף", lambda s: s["best_streak"] >= 30),
    "inviter": ("🤝 הביא חבר", lambda s: s["invited"] >= 1),
    "inviter_5": ("🌟 הביא 5 חברים", lambda s: s["invited"] >= 5),
    "veteran": ("🗓 שנה איתנו", lambda s: s["days_since_join"] >= 365),
}

# quote_of_day: short, well-known lines (translated), the film named next to each
QUOTES = [
    ("החיים הם כמו קופסת שוקולדים. אף פעם אי אפשר לדעת מה תקבל.", "פורסט גאמפ"),
    ("שהכוח יהיה איתך.", "מלחמת הכוכבים"),
    ("אני אחזור.", "שליחות קטלנית"),
    ("לאינסוף ומעבר לו!", "צעצוע של סיפור"),
    ("הבית הוא המקום הכי טוב שיש.", "הקוסם מארץ עוץ"),
    ("תמשיכי לשחות.", "מוצאים את נמו"),
    ("כל מה שעלינו להחליט הוא מה לעשות עם הזמן שניתן לנו.", "שר הטבעות"),
    ("עם כוח גדול באה אחריות גדולה.", "ספיידרמן"),
    ("אף אחד לא מושלם.", "חמים וטעים"),
    ("מחר הוא יום חדש.", "חלף עם הרוח"),
    ("הקאפקייק הכי טעים הוא זה שחולקים.", "רטטוי"),
    ("לפעמים הדבר הנכון והדבר הקל הם לא אותו דבר.", "הארי פוטר"),
    ("העבר יכול לכאוב, אבל אפשר לברוח ממנו או ללמוד ממנו.", "מלך האריות"),
    ("כל אחד יכול לבשל.", "רטטוי"),
    ("יש לי הרגשה שאנחנו כבר לא בקנזס.", "הקוסם מארץ עוץ"),
    ("החיים זזים מהר. אם לא עוצרים להסתכל מסביב, אפשר לפספס אותם.", "יום חופש מטורף"),
]

INVITE_BONUS = 5          # referral_rewards: extra new songs / downloads a day for each friend who joined
TRIAL_BONUS = 10          # trial_period: extra for the first 7 days
ON = features.on


def now_il() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem"))
    except Exception:  # noqa: BLE001
        return datetime.utcnow() + timedelta(hours=2)


def quiet_now(now: datetime | None = None, start: int = 23, end: int = 7) -> bool:
    h = (now or now_il()).hour
    return h >= start or h < end if start > end else start <= h < end


class Community:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._errors: list[float] = []
        self._disk_warned = 0.0
        self._held = False
        register_entries()

    # ================================================================ users
    def seen(self, uid: int, who: dict | None = None, source: str = "") -> dict:
        """Called on every private message / app call. -> {"new": bool, "back_after": days or 0}"""
        who = who or {}
        now = time.time()
        today = features.today()
        r = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        name = " ".join(f"{who.get('first_name', '')} {who.get('last_name', '')}".split())[:64]
        if not r:
            self.db.x("INSERT OR IGNORE INTO users(id,first_seen,last_seen,name,username,streak,best_streak,streak_day,uses,days) "
                      "VALUES(?,?,?,?,?,1,1,?,1,1)", (uid, now, now, name, (who.get("username") or "")[:64], today), mark_dirty=False)
            more = getattr(self.hub, "more", None)
            if more:                                   # wave 7: join_source, new_user_template
                try:
                    more.on_new(uid, source or "app")
                except Exception:  # noqa: BLE001
                    log.exception("new user hooks")
            return {"new": True, "back_after": 0}
        if "inactive" in r.keys() and r["inactive"]:    # wave 7: purge_blocked_users - who is back is counted again
            self.db.x("UPDATE users SET inactive=0 WHERE id=?", (uid,), mark_dirty=False)
        gap = now - r["last_seen"]
        streak, best, days = r["streak"], r["best_streak"], r["days"]
        if r["streak_day"] != today:
            y = (datetime.fromisoformat(today) - timedelta(days=1)).date().isoformat()
            streak = streak + 1 if r["streak_day"] == y else 1
            best, days = max(best, streak), days + 1
        self.db.x("UPDATE users SET last_seen=?, uses=uses+1, streak=?, best_streak=?, streak_day=?, days=?, "
                  "name=CASE WHEN ?!='' THEN ? ELSE name END, username=CASE WHEN ?!='' THEN ? ELSE username END WHERE id=?",
                  (now, streak, best, today, days, name, name, who.get("username") or "", (who.get("username") or "")[:64], uid),
                  mark_dirty=False)
        return {"new": False, "back_after": int(gap // 86400) if gap >= 30 * 86400 else 0}

    def user(self, uid: int) -> dict | None:
        r = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        return dict(r) if r else None

    def display(self, uid: int) -> str:
        r = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        if r and "nickname" in r.keys() and r["nickname"] and features.on("display_name"):     # wave 6 D: the chosen name
            return r["nickname"]
        if r and r["name"]:
            return r["name"]
        return f"@{r['username']}" if r and r["username"] else f"משתמש {uid}"

    async def on_private(self, uid: int, who: dict, text: str, send) -> None:
        """Bot hook (every private message of an allowed user). `send(text, markup=None)` answers in the chat."""
        more = getattr(self.hub, "more", None)
        st = self.seen(uid, who, more.source_of(text, int(text[11:].strip()) if text.startswith("/start ref_") and text[11:].strip().isdigit() else 0)
                       if more else "")
        if st["new"]:
            if more and ON("new_user_template") and more.template().get("message"):
                await send(more.template()["message"])
            ref = 0
            if text.startswith("/start ref_") and text[11:].strip().isdigit():
                ref = int(text[11:].strip())
            if ref and ref != uid and ON("invite_links") and self.db.one("SELECT 1 FROM users WHERE id=?", (ref,)):
                self.db.x("UPDATE users SET ref_by=? WHERE id=?", (ref, uid))
                await self._tell(ref, f"🤝 {self.display(uid)} הצטרף לבוט דרך הקישור שלך!"
                                 + (f" קיבלת עוד {INVITE_BONUS} הורדות ביום." if ON("referral_rewards") else ""))
                self.check_badges(ref)
            if ON("notify_new_user"):
                by = f" (הוזמן על ידי {self.display(ref)})" if ref and ON("invite_links") else ""
                await self.hub.notify_admins(f"👋 משתמש חדש: {self.display(uid)} ({uid}){by}")
            if ON("trial_period"):
                await send(f"🎁 ברוכים הבאים! בשבוע הראשון יש לכם עוד {TRIAL_BONUS} הורדות ושירים חדשים ביום.")
            return
        if st["back_after"] and ON("welcome_back_msg"):
            await send(f"👋 טוב לראות אותך שוב! עברו {st['back_after']} ימים. מה חדש: /start")
        u = self.user(uid)
        if ON("badges"):
            for b in self.check_badges(uid):
                await send(f"🏅 תג חדש: {b}")
        if ON("rating_prompt") and u and not u["rated"] and u["uses"] >= 40 and u["days"] >= 3:
            self.db.x("UPDATE users SET rated=1 WHERE id=?", (uid,))
            await send("🙂 נראה שהבוט משמש אותך הרבה. איך הוא בעיניך?",
                       {"inline_keyboard": [[{"text": "😍 מעולה", "callback_data": "cm:rate:5"}, {"text": "🙂 טוב", "callback_data": "cm:rate:4"},
                                             {"text": "😕 יש מה לשפר", "callback_data": "cm:rate:2"}]]})

    # ================================================================ quotas (trial_period, referral_rewards)
    def invited(self, uid: int) -> int:
        return self.db.one("SELECT COUNT(*) c FROM users WHERE ref_by=?", (uid,))["c"]

    def quota_bonus(self, uid: int) -> int:
        bonus = 0
        u = self.db.one("SELECT first_seen FROM users WHERE id=?", (uid,))
        sec = getattr(self.hub, "sec", None)
        if ON("trial_period") and u and time.time() - u["first_seen"] < 7 * 86400 and not (sec and sec.trial_blocked(uid)):
            bonus += TRIAL_BONUS                                  # (dup_account_guard, wave 8: not for a run of new accounts)
        if ON("referral_rewards"):
            bonus += INVITE_BONUS * min(self.invited(uid), 20)
        return bonus

    # ================================================================ invites and the leaderboard
    async def invite_link(self, uid: int) -> str:
        bot = await self.hub.bot_username()
        return f"https://t.me/{bot}?start=ref_{uid}" if bot else ""

    def leaderboard(self, n: int = 10) -> list[dict]:
        rows = self.db.q("SELECT ref_by uid, COUNT(*) c FROM users WHERE ref_by!=0 GROUP BY ref_by ORDER BY c DESC LIMIT ?", (n,))
        return [{"uid": r["uid"], "name": self.display(r["uid"]), "count": r["c"]} for r in rows]

    def referrals(self, limit: int = 200) -> list[dict]:
        rows = self.db.q("SELECT id, ref_by, first_seen FROM users WHERE ref_by!=0 ORDER BY first_seen DESC LIMIT ?", (limit,))
        return [{"user": self.display(r["id"]), "uid": r["id"], "by": self.display(r["ref_by"]), "by_uid": r["ref_by"],
                 "ts": r["first_seen"]} for r in rows]

    # ================================================================ profile, streak, badges
    def stats(self, uid: int) -> dict:
        u = self.user(uid) or {"first_seen": time.time(), "streak": 0, "best_streak": 0, "days": 0, "uses": 0}
        one = lambda sql: (self.db.one(sql, (uid,)) or {"c": 0})["c"]  # noqa: E731
        movies = one("SELECT COUNT(DISTINCT movie_id) c FROM sent_log WHERE user_id=?") if self._has("sent_log") else 0
        songs = one("SELECT COUNT(*) c FROM music_plays WHERE user_id=?") if self._has("music_plays") else 0
        return {"movies": movies, "songs": songs, "days": u["days"], "streak": u["streak"], "best_streak": u["best_streak"],
                "uses": u["uses"], "invited": self.invited(uid), "since": u["first_seen"],
                "days_since_join": int((time.time() - u["first_seen"]) // 86400)}

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def check_badges(self, uid: int) -> list[str]:
        """-> titles of badges earned just now."""
        if not ON("badges"):
            return []
        st = self.stats(uid)
        have = {r["badge"] for r in self.db.q("SELECT badge FROM badges WHERE user_id=?", (uid,))}
        new = []
        for k, (title, test) in BADGES.items():
            if k not in have and test(st):
                self.db.x("INSERT OR IGNORE INTO badges(user_id,badge,ts) VALUES(?,?,?)", (uid, k, time.time()), mark_dirty=False)
                new.append(title)
        return new

    def badges(self, uid: int) -> list[dict]:
        have = {r["badge"]: r["ts"] for r in self.db.q("SELECT badge, ts FROM badges WHERE user_id=?", (uid,))}
        return [{"key": k, "title": t, "has": k in have, "ts": have.get(k, 0)} for k, (t, _) in BADGES.items()]

    def profile(self, uid: int) -> dict:
        out: dict = {}
        if ON("profile_card"):
            out["stats"] = self.stats(uid)
        if ON("daily_streak"):
            u = self.user(uid) or {}
            out["streak"] = {"now": u.get("streak", 0), "best": u.get("best_streak", 0)}
        if ON("badges"):
            self.check_badges(uid)
            out["badges"] = self.badges(uid)
        if ON("invite_links") or ON("share_bot_button"):
            out["invited"] = self.invited(uid)
        if ON("referral_rewards") or ON("trial_period"):
            out["bonus"] = self.quota_bonus(uid)
        if ON("leaderboard_inviters"):
            out["leaderboard"] = [{"name": x["name"], "count": x["count"], "me": x["uid"] == uid} for x in self.leaderboard()]
        if ON("quote_of_day"):
            out["quote_sub"] = bool(self.db.one("SELECT 1 FROM quote_subs WHERE user_id=?", (uid,)))
        return out

    # ================================================================ feedback (feedback_form, anonymous_feedback)
    def add_feedback(self, uid: int | None, text: str, kind: str = "idea", anon: bool = False) -> int:
        from .sec import clean_text                       # sanitize_free_text (wave 8)
        text = clean_text(" ".join(str(text).split()))[:1500]
        if len(text) < 2:
            raise ValueError("ההודעה ריקה")
        if anon and not ON("anonymous_feedback"):
            raise ValueError("משוב אנונימי כבוי כרגע")
        if not anon and not ON("feedback_form"):
            raise ValueError("התכונה כבויה כרגע")
        return self.db.x("INSERT INTO feedback(user_id,text,kind,ts) VALUES(?,?,?,?)",
                         (None if anon else uid, text, kind if kind in ("idea", "bug", "rating", "other") else "other", time.time()))

    def feedback_list(self, status: str = "") -> list[dict]:
        rows = self.db.q("SELECT * FROM feedback" + (" WHERE status=?" if status else "") + " ORDER BY ts DESC LIMIT 200",
                         (status,) if status else ())
        return [dict(r, who=self.display(r["user_id"]) if r["user_id"] else "אנונימי") for r in rows]

    def feedback_set(self, fid: int, status: str) -> None:
        if status not in ("new", "seen", "done"):
            raise ValueError("מצב לא מוכר")
        self.db.x("UPDATE feedback SET status=? WHERE id=?", (status, fid))

    # ================================================================ community_requests_vote
    def vote_request(self, uid: int, rid: int, val: bool = True) -> int:
        if not ON("community_requests_vote"):
            raise ValueError("התכונה כבויה כרגע")
        if not self.db.one("SELECT 1 FROM movie_requests WHERE id=? AND status='open'", (rid,)):
            raise ValueError("הבקשה לא נמצאה או כבר מולאה")
        if val:
            self.db.x("INSERT OR IGNORE INTO request_votes(request_id,user_id) VALUES(?,?)", (rid, uid))
        else:
            self.db.x("DELETE FROM request_votes WHERE request_id=? AND user_id=?", (rid, uid))
        return self.db.one("SELECT COUNT(*) c FROM request_votes WHERE request_id=?", (rid,))["c"]

    def open_requests(self, uid: int) -> list[dict]:
        rows = self.db.q("SELECT r.id, r.query, r.ts, r.user_id, (SELECT COUNT(*) FROM request_votes v WHERE v.request_id=r.id) votes, "
                         "EXISTS(SELECT 1 FROM request_votes v WHERE v.request_id=r.id AND v.user_id=?) mine "
                         "FROM movie_requests r WHERE r.status='open' ORDER BY votes DESC, r.ts DESC LIMIT 100", (uid,))
        return [{"id": r["id"], "query": r["query"], "ts": r["ts"], "votes": r["votes"] + 1, "mine": bool(r["mine"]) or r["user_id"] == uid}
                for r in rows]

    # ================================================================ public_lists
    def make_public_list(self, uid: int, title: str, movie_ids: list[int]) -> str:
        if not ON("public_lists"):
            raise ValueError("התכונה כבויה כרגע")
        import secrets
        ids = [int(m) for m in movie_ids if str(m).isdigit()][:100]
        if not ids:
            raise ValueError("הרשימה ריקה")
        tok = secrets.token_urlsafe(6)
        self.db.x("INSERT INTO public_lists(token,owner,title,items,ts) VALUES(?,?,?,?,?)",
                  (tok, uid, " ".join(str(title).split())[:80] or "הרשימה שלי", json.dumps(ids), time.time()))
        return tok

    def public_list(self, token: str) -> dict:
        r = self.db.one("SELECT * FROM public_lists WHERE token=?", (token,))
        if not r:
            raise ValueError("הרשימה לא נמצאה")
        self.db.x("UPDATE public_lists SET views=views+1 WHERE token=?", (token,), mark_dirty=False)
        ids = json.loads(r["items"])
        rows = {m["id"]: m for m in self.db.q(f"SELECT * FROM movies WHERE hidden=0 AND rvis(id) AND id IN ({','.join('?' * len(ids))})", tuple(ids))} if ids else {}
        cards = self.hub.movies.cards([rows[i] for i in ids if i in rows])
        return {"title": r["title"], "by": self.display(r["owner"]), "items": cards, "views": r["views"] + 1}

    def my_public_lists(self, uid: int) -> list[dict]:
        return [{"token": r["token"], "title": r["title"], "n": len(json.loads(r["items"])), "views": r["views"]}
                for r in self.db.q("SELECT * FROM public_lists WHERE owner=? ORDER BY ts DESC", (uid,))]

    # ================================================================ watch_together
    def watch_invite(self, uid: int, movie_id: int) -> str:
        if not ON("watch_together"):
            raise ValueError("התכונה כבויה כרגע")
        import secrets
        if not self.db.one("SELECT 1 FROM movies WHERE id=? AND hidden=0 AND rvis(id)", (movie_id,)):
            raise ValueError("הכותר לא נמצא")
        tok = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")
        self.db.x("INSERT INTO watch_invites(token,movie_id,host,ts) VALUES(?,?,?,?)", (tok, movie_id, uid, time.time()))
        return tok

    async def watch_join(self, uid: int, token: str) -> int:
        """-> movie id. The host hears that the friend is in."""
        r = self.db.one("SELECT * FROM watch_invites WHERE token=?", (token,))
        if not r or time.time() - r["ts"] > 3 * 86400:
            raise ValueError("ההזמנה פגה")
        joined = [int(x) for x in r["joined"].split(",") if x]
        if uid != r["host"] and uid not in joined:
            joined.append(uid)
            self.db.x("UPDATE watch_invites SET joined=? WHERE token=?", (",".join(map(str, joined)), token))
            t = self.db.one("SELECT title FROM movies WHERE id=?", (r["movie_id"],))
            await self._tell(r["host"], f"🍿 {self.display(uid)} הצטרף לצפייה ב{t['title'] if t else 'סרט'}. אפשר להתחיל ביחד!",
                             {"inline_keyboard": [[{"text": "▶️ מתחילים עכשיו", "callback_data": f"cm:wgo:{token}"}]]})
        return r["movie_id"]

    async def watch_go(self, uid: int, token: str) -> int:
        """The host pressed "start now": everyone who joined gets a nudge at the same moment."""
        r = self.db.one("SELECT * FROM watch_invites WHERE token=? AND host=?", (token, uid))
        if not r:
            raise ValueError("ההזמנה לא נמצאה")
        n = 0
        for x in [int(x) for x in r["joined"].split(",") if x]:
            n += await self._tell(x, f"▶️ {self.display(uid)} מתחיל עכשיו! לחצו ▶️ אצלכם באותו רגע.")
        return n

    # ================================================================ polls
    def poll_create(self, question: str, options: list[str]) -> int:
        if not ON("polls"):
            raise ValueError("התכונה כבויה כרגע")
        q = " ".join(question.split())[:250]
        opts = [" ".join(o.split())[:100] for o in options if o.strip()][:10]
        if not q or len(opts) < 2:
            raise ValueError("צריך שאלה ולפחות 2 תשובות")
        return self.db.x("INSERT INTO polls(question,options,ts) VALUES(?,?,?)", (q, json.dumps(opts, ensure_ascii=False), time.time()))

    async def poll_send(self, pid: int) -> int:
        p = self.db.one("SELECT * FROM polls WHERE id=?", (pid,))
        if not p:
            raise ValueError("הסקר לא נמצא")
        sent = 0
        for u in self.db.q("SELECT id FROM users WHERE last_seen>? ORDER BY last_seen DESC LIMIT 2000", (time.time() - 60 * 86400,)):
            if self._muted(u["id"]):
                continue
            try:
                res = await self.hub.tg.call("sendPoll", chat_id=u["id"], question=p["question"], options=json.loads(p["options"]),
                                             is_anonymous=False)
                tp = ((res or {}).get("poll") or {}).get("id")
                if tp:
                    self.db.x("INSERT OR REPLACE INTO poll_msgs(tg_poll,poll_id,user_id) VALUES(?,?,?)", (tp, pid, u["id"]), mark_dirty=False)
                sent += 1
            except Exception:  # noqa: BLE001 - a user who blocked the bot
                pass
            await asyncio.sleep(0.05)
        self.db.x("UPDATE polls SET sent=? WHERE id=?", (sent, pid))
        return sent

    def poll_answer(self, ans: dict) -> None:
        m = self.db.one("SELECT poll_id FROM poll_msgs WHERE tg_poll=?", (str(ans.get("poll_id")),))
        uid = (ans.get("user") or {}).get("id")
        if not m or not uid:
            return
        opts = ans.get("option_ids") or []
        if opts:
            self.db.x("INSERT OR REPLACE INTO poll_votes(poll_id,user_id,opt) VALUES(?,?,?)", (m["poll_id"], uid, int(opts[0])))
        else:
            self.db.x("DELETE FROM poll_votes WHERE poll_id=? AND user_id=?", (m["poll_id"], uid))

    def poll_results(self) -> list[dict]:
        out = []
        for p in self.db.q("SELECT * FROM polls ORDER BY ts DESC LIMIT 20"):
            opts = json.loads(p["options"])
            cnt = {r["opt"]: r["c"] for r in self.db.q("SELECT opt, COUNT(*) c FROM poll_votes WHERE poll_id=? GROUP BY opt", (p["id"],))}
            out.append({"id": p["id"], "question": p["question"], "sent": p["sent"], "ts": p["ts"],
                        "options": [{"text": o, "votes": cnt.get(i, 0)} for i, o in enumerate(opts)]})
        return out

    # ================================================================ quote_of_day
    def quote_today(self) -> tuple[str, str]:
        return QUOTES[datetime.fromisoformat(features.today()).toordinal() % len(QUOTES)]

    def quote_sub(self, uid: int, val: bool) -> bool:
        if val:
            self.db.x("INSERT OR IGNORE INTO quote_subs(user_id,ts) VALUES(?,?)", (uid, time.time()))
        else:
            self.db.x("DELETE FROM quote_subs WHERE user_id=?", (uid,))
        return val

    # ================================================================ group_bot_commands
    async def on_group(self, m: dict) -> bool:
        """/movie <name> in a group: a short list with links to the bot (files are sent in private only)."""
        if not ON("group_bot_commands"):
            return False
        text = (m.get("text") or "").strip()
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd not in ("/movie", "/movies", "/film"):
            return False
        chat = m["chat"]["id"]
        if not rest.strip():
            await self.hub.tg.send_message(chat, "כתבו: /movie שם הסרט")
            return True
        found = self.hub.movies.search(rest.strip(), 6)
        bot = await self.hub.bot_username()
        if not found:
            await self.hub.tg.send_message(chat, f"🔎 לא מצאתי את \"{rest.strip()[:60]}\".")
            return True
        rows = [[{"text": f"{c['title']}" + (f" ({c['year']})" if c.get("year") else ""), "url": f"https://t.me/{bot}?start=mv_{c['id']}"}]
                for c in found] if bot else []
        await self.hub.tg.send_message(chat, f"🎬 נמצאו {len(found)} תוצאות. לחיצה פותחת אצלכם בפרטי:",
                                       **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))
        return True

    # ================================================================ notifications to the admins
    def hold_admin(self, text: str) -> bool:
        """quiet_hours / notify_digest_mode: True = queued, sent later in one message."""
        if self._held:
            return False
        if (ON("quiet_hours") and quiet_now()) or ON("notify_digest_mode"):
            self.db.x("INSERT INTO admin_queue(text,ts) VALUES(?,?)", (text[:1500], time.time()), mark_dirty=False)
            return True
        return False

    async def flush_admin(self, force: bool = False) -> int:
        if ON("quiet_hours") and quiet_now() and not force:
            return 0
        if ON("notify_digest_mode") and not force:
            last = float(self.db.meta_get("cm:digest_ts", "0") or 0)
            if time.time() - last < 3600:
                return 0
        rows = self.db.q("SELECT * FROM admin_queue ORDER BY id")
        if not rows:
            return 0
        self.db.meta_set("cm:digest_ts", str(time.time()))
        self.db.x("DELETE FROM admin_queue WHERE id<=?", (rows[-1]["id"],), mark_dirty=False)
        lines = [f"• {datetime.fromtimestamp(r['ts']).strftime('%H:%M')} {r['text']}" for r in rows]
        body, chunks = "", []
        for ln in lines:
            if len(body) + len(ln) > 3500:
                chunks.append(body)
                body = ""
            body += ln + "\n"
        chunks.append(body)
        self._held = True
        try:
            for i, ch in enumerate(chunks):
                await self.hub.notify_admins((f"📬 סיכום התראות ({len(rows)})\n" if i == 0 else "") + ch.strip())
        finally:
            self._held = False
        return len(rows)

    async def error_tick(self, where: str) -> None:
        """notify_error_burst: 5 errors within a minute -> one message (then quiet for 10 minutes)."""
        if not ON("notify_error_burst"):
            return
        now = time.time()
        self._errors = [t for t in self._errors if now - t < 60] + [now]
        if len(self._errors) >= 5 and now - float(self.db.meta_get("cm:burst_ts", "0") or 0) > 600:
            self.db.meta_set("cm:burst_ts", str(now))
            await self.hub.notify_admins(f"🚨 {len(self._errors)} שגיאות בדקה האחרונה (האחרונה ב: {where[:80]}). כדאי לבדוק את היומן.")

    async def key_cooldown(self, provider: str, seconds: float, error: str) -> None:
        """notify_key_exhausted: a key went to a long wait (quota / bad key). Once per key per 6 hours."""
        if not ON("notify_key_exhausted") or seconds < 600:
            return
        k = f"cm:keyw:{provider}"
        if time.time() - float(self.db.meta_get(k, "0") or 0) < 6 * 3600:
            return
        self.db.meta_set(k, str(time.time()))
        mins = int(seconds // 60)
        await self.hub.notify_admins(f"🔑 מפתח של {provider} נכנס להמתנה של {mins // 60} שע' {mins % 60} דק' ({error[:80]}).")

    async def check_disk(self) -> None:
        if not ON("notify_disk_low"):
            return
        try:
            du = shutil.disk_usage(getattr(self.hub.s, "data_dir", ".") or ".")
        except OSError:
            return
        free = du.free / du.total if du.total else 1
        if free < 0.10 and time.time() - self._disk_warned > 12 * 3600:
            self._disk_warned = time.time()
            await self.hub.notify_admins(f"💾 נשאר מעט מקום בדיסק: {free * 100:.1f}% פנוי ({du.free // 2**30} GB).")

    async def on_scan_done(self, report: dict) -> None:
        if ON("notify_scan_done"):
            await self.hub.notify_admins("✅ סריקת הקטלוג הסתיימה\n" + (report.get("text") or report.get("short") or "")[:1500])

    async def on_request(self, uid: int, query: str) -> None:
        if ON("notify_user_requests"):
            await self.hub.notify_admins(f"🙋 בקשה חדשה מ{self.display(uid)}: {query[:100]}")

    async def job_done(self, uid: int, name: str, secs: float, ok: bool) -> None:
        """notify_user_job_done: a long job (over a minute) gets its own message, so the phone rings."""
        if ON("notify_user_job_done") and secs >= 60 and not self._muted(uid):
            await self._tell(uid, f"{'✅' if ok else '❌'} {name} {'הסתיימה' if ok else 'נכשלה'} ({int(secs // 60)} דק').")

    # ================================================================ the daily loop
    def new_titles_since(self, ts: float, limit: int = 30) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, title, year, type FROM movies WHERE hidden=0 AND rvis(id) AND added>? ORDER BY added DESC LIMIT ?",
                                           (ts, limit))]

    async def daily(self) -> None:
        now = now_il()
        today = features.today()
        if ON("notify_catalog_changes") and now.hour >= 9 and self.db.meta_get("cm:catday", "") != today:
            self.db.meta_set("cm:catday", today)
            new = self.new_titles_since(time.time() - 86400, 40)
            if new:
                await self.hub.notify_admins(f"🗞 נכנסו {len(new)} כותרים ב-24 השעות האחרונות:\n" + "\n".join(f"• {t['title']}" + (f" ({t['year']})" if t["year"] else "")
                                                                                                       for t in new[:25]))
        if ON("quote_of_day") and now.hour >= 10 and self.db.meta_get("cm:quoteday", "") != today:
            self.db.meta_set("cm:quoteday", today)
            q, film = self.quote_today()
            for r in self.db.q("SELECT user_id FROM quote_subs"):
                text, mk = f"🎬 הציטוט של היום:\n\n„{q}”\n— {film}", {"inline_keyboard": [[{"text": "🔕 להפסיק", "callback_data": "cm:quote:0"}]]}
                nt = getattr(self.hub, "notifs", None)
                if nt:
                    await nt.send(r["user_id"], "quotes", text, markup=mk)
                elif not self._muted(r["user_id"]):
                    await self._tell(r["user_id"], text, mk)
                await asyncio.sleep(0.05)
        if ON("telegram_channel_news"):
            await self.channel_news()

    async def channel_news(self) -> int:
        ch = str(features.cfg("telegram_channel_news", "channel", "") or self.db.meta_get("cm:news_channel", "")).strip()
        if not ch:
            return 0
        last = float(self.db.meta_get("cm:news_ts", "0") or 0) or time.time() - 3600
        new = self.new_titles_since(last, 30)
        if not new:
            return 0
        self.db.meta_set("cm:news_ts", str(time.time()))
        bot = await self.hub.bot_username()
        lines = [f"• {t['title']}" + (f" ({t['year']})" if t["year"] else "") for t in new[:25]]
        kb = {"inline_keyboard": [[{"text": "🎬 לבוט", "url": f"https://t.me/{bot}"}]]} if bot else None
        try:
            await self.hub.tg.send_message(int(ch) if ch.lstrip("-").isdigit() else ch, "🆕 חדש בקטלוג:\n" + "\n".join(lines),
                                           **({"reply_markup": kb} if kb else {}))
        except Exception as e:  # noqa: BLE001
            log.warning("channel news failed: %s", e)
            return 0
        return len(new)

    async def loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            for fn in (self.flush_admin, self.check_disk, self.daily):
                try:
                    await fn()
                except Exception as e:  # noqa: BLE001 - one step never stops the others
                    log.warning("community %s: %s", fn.__name__, e)
            await asyncio.sleep(600)

    # ================================================================ helpers
    def _muted(self, uid: int) -> bool:
        try:
            from . import wave3
            return wave3.muted(self.db, uid)
        except Exception:  # noqa: BLE001
            return False

    async def _tell(self, uid: int, text: str, markup: dict | None = None) -> int:
        try:
            await self.hub.tg.send_message(uid, text, **({"reply_markup": markup} if markup else {}))
            return 1
        except Exception:  # noqa: BLE001 - blocked the bot / never started it
            return 0

    def admin_overview(self) -> dict:
        n = lambda sql, a=(): self.db.one(sql, a)["c"]  # noqa: E731
        now = time.time()
        return {"users": n("SELECT COUNT(*) c FROM users"), "active_7": n("SELECT COUNT(*) c FROM users WHERE last_seen>?", (now - 7 * 86400,)),
                "new_7": n("SELECT COUNT(*) c FROM users WHERE first_seen>?", (now - 7 * 86400,)),
                "feedback_new": n("SELECT COUNT(*) c FROM feedback WHERE status='new'"),
                "queued": n("SELECT COUNT(*) c FROM admin_queue")}

    def random_quote(self) -> tuple[str, str]:
        return random.choice(QUOTES)


ME_KEYS = ("profile_card", "badges", "daily_streak", "feedback_form", "anonymous_feedback", "community_requests_vote",
           "public_lists", "invite_links", "share_bot_button", "leaderboard_inviters", "quote_of_day", "referral_rewards",
           # wave 6 D
           "multi_profiles", "profile_avatar", "display_name", "membership_status", "quota_meter", "activity_feed", "export_my_lists",
           "import_lists", "delete_account", "link_devices", "logout_all", "genre_prefs", "content_lang_pref", "user_quiet_hours",
           "whoami_card", "notif_center", "notif_types", "snooze_notifs", "support_ticket", "faq_section", "report_problem")


def register_entries() -> None:
    """The surface adapter: commands and settings rows of wave 6 A appear only while their idea is on."""
    from .registry.surfaces import cmd, register_feature, row

    def me_open(ctx) -> bool:
        return bool(ctx["viewer"].uid) and any(ctx["reg"].is_on(k) for k in ME_KEYS if ctx["reg"].has(k))
    register_feature("community_me", core=True, when=me_open,
                     app=[row("me", "האזור שלי", "user", "settings", "me.html", order=80, kind="settings_row")],
                     mini=[row("me", "האזור שלי", "user", "settings", "me.html", order=80, kind="settings_row")])
    register_feature("profile_card", bot=[cmd("me", "👤 הפרופיל שלי", order=80)])
    register_feature("share_bot_button", bot=[cmd("invite", "🤝 הזמנת חבר", order=81)])
    register_feature("leaderboard_inviters", bot=[cmd("top", "🏆 מי הביא הכי הרבה חברים", order=82)])
    register_feature("quote_of_day", bot=[cmd("quote", "🎬 ציטוט היום", order=83)])
    register_feature("anonymous_feedback", bot=[cmd("anon", "🕶 משוב אנונימי", order=84)])
    register_feature("community_requests_vote", bot=[cmd("votes", "🙋 הצבעה על סרטים שמבקשים", order=86)])
    register_feature("search_history_clear", bot=[cmd("clearsearch", "🧹 ניקוי היסטוריית החיפוש", order=87)])
    register_feature("polls", bot=[cmd("poll", "📊 סקר למשתמשים", roles="admin", order=85)])
    register_feature("public_status_page", app=[row("status", "מצב השירות", "pulse", "settings", "status.html", order=95, kind="settings_row")],
                     mini=[row("status", "מצב השירות", "pulse", "settings", "status.html", order=95, kind="settings_row")])
    register_feature("download_page", app=[row("download", "הורדת האפליקציות", "down", "settings", "download.html", order=96, kind="settings_row")],
                     mini=[row("download", "הורדת האפליקציות", "down", "settings", "download.html", order=96, kind="settings_row")])
