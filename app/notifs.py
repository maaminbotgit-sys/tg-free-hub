"""Wave 6, part D (2.16.0): notifications and communication.

notif_center, unread_badge, notif_types, daily_digest_user, resume_reminder, bot_scheduled_msgs, notif_quick_actions,
snooze_notifs, request_fulfilled_alert, system_msgs_he, support_ticket, faq_section, report_problem, support_autoreply.
Every idea is behind its own switch (features.on).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime

from . import features

on = features.on
log = logging.getLogger("notifs")

KINDS = {"episodes": "📺 פרקים חדשים בסדרות שאני עוקב", "requests": "🙋 בקשות שנענו", "songs": "🎵 שירים חדשים של אמנים שאני עוקב",
         "digest": "🗞 סיכום יומי של מה שחדש", "reminders": "⏰ תזכורות להמשיך לצפות", "system": "📢 הודעות מהמנהל",
         "community": "🤝 חברים והזמנות", "quotes": "🎬 ציטוט היום"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, link TEXT NOT NULL DEFAULT '', ts REAL NOT NULL, read INTEGER NOT NULL DEFAULT 0, remind_at REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_notifs_user ON notifications(user_id, read);
CREATE TABLE IF NOT EXISTS notif_prefs(user_id INTEGER PRIMARY KEY, off TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS scheduled_msgs(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, at REAL NOT NULL,
  target TEXT NOT NULL DEFAULT 'all', sent INTEGER NOT NULL DEFAULT 0, by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, subject TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', kind TEXT NOT NULL DEFAULT 'support', info TEXT NOT NULL DEFAULT '', ts REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ticket_msgs(id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, from_admin INTEGER NOT NULL,
  text TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS faq(id INTEGER PRIMARY KEY AUTOINCREMENT, q TEXT NOT NULL, a TEXT NOT NULL, keys TEXT NOT NULL DEFAULT '',
  ord INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS remind_log(user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, ts REAL NOT NULL, PRIMARY KEY(user_id, movie_id));
"""
STARTER_FAQ = [
    ("איך מקבלים סרט?", "פותחים את הסרט בדף הסרטים או מחפשים בבוט, ולוחצים על הקובץ. הוא נשלח אליכם לצ'אט עם הבוט.", "סרט,לקבל,שולח,קובץ"),
    ("למה לא הגיע לי קובץ?", "ודאו ששלחתם /start לבוט ושלא חסמתם אותו. קובץ גדול לוקח כמה שניות. אם זה חוזר, דווחו על הקובץ.", "לא הגיע,לא קיבלתי,לא עובד,נשלח"),
    ("איך מורידים שיר לטלפון?", "בנגן לוחצים \"הורדה\". אפשר לבחור פורמט ואיכות בהגדרות המוזיקה.", "שיר,הורדה,mp3,להוריד"),
    ("איך מבקשים סרט שאין?", "בדף הסרטים ← האזור שלי ← בקשת סרט, או בבוט /request ושם הסרט. תקבלו הודעה כשהוא ייכנס.", "בקשה,אין,חסר,לבקש"),
]


class Notifs:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            if not self.db.conn.execute("SELECT 1 FROM faq LIMIT 1").fetchone():
                self.db.conn.executemany("INSERT INTO faq(q,a,keys,ord) VALUES(?,?,?,?)", [(q, a, k, i) for i, (q, a, k) in enumerate(STARTER_FAQ)])
            self.db.conn.commit()

    # ================================================================ sending to a user
    def wants(self, uid: int, kind: str) -> bool:
        if not on("notif_types"):
            return True
        r = self.db.one("SELECT off FROM notif_prefs WHERE user_id=?", (uid,))
        return not r or kind not in (r["off"] or "").split(",")

    def set_types(self, uid: int, off: list[str]) -> list[str]:
        if not on("notif_types"):
            raise ValueError("התכונה כבויה כרגע")
        off = [k for k in off if k in KINDS]
        self.db.x("INSERT OR REPLACE INTO notif_prefs(user_id,off) VALUES(?,?)", (uid, ",".join(off)))
        return off

    def types(self, uid: int) -> list[dict]:
        r = self.db.one("SELECT off FROM notif_prefs WHERE user_id=?", (uid,))
        off = set((r["off"] if r else "").split(","))
        return [{"key": k, "label": v, "on": k not in off} for k, v in KINDS.items()]

    async def send(self, uid: int, kind: str, text: str, link: str = "", markup: dict | None = None, force: bool = False) -> bool:
        """The one door for messages the bot starts by itself: kept in the center, filtered by the user's choices,
        quiet when muted (the message stays in the center), with quick buttons."""
        if not self.wants(uid, kind) and not force:
            return False
        acc = getattr(self.hub, "account", None)
        if acc:
            text = acc.he(uid, text)
        nid = 0
        if on("notif_center"):
            nid = self.db.x("INSERT INTO notifications(user_id,kind,text,link,ts) VALUES(?,?,?,?,?)", (uid, kind, text[:1500], link[:200], time.time()),
                            mark_dirty=False)
        from . import wave3
        if wave3.muted(self.db, uid) and not force:
            return False
        markup = markup or self.quick(uid, nid, link)
        if not markup and kind == "requests" and on("request_fulfilled_alert") and re.match(r"mv_\d+$", link or ""):
            markup = {"inline_keyboard": [[{"text": "🎬 לכותר", "callback_data": "mv:" + link[3:]}]]}   # the request -> its title
        try:
            await self.hub.tg.send_message(uid, text, **({"reply_markup": markup} if markup else {}))
            return True
        except Exception:  # noqa: BLE001 - blocked the bot / never started it
            return False

    def quick(self, uid: int, nid: int, link: str) -> dict | None:
        """notif_quick_actions: ▶️ now, ⏰ later."""
        if not on("notif_quick_actions"):
            return None
        row = []
        m = re.match(r"mv_(\d+)$", link or "")
        if m:
            row.append({"text": "▶️ לצפייה עכשיו", "callback_data": f"mv:{m.group(1)}"})
        if nid:
            row.append({"text": "⏰ הזכר לי בעוד 3 שעות", "callback_data": f"nt:later:{nid}"})
        return {"inline_keyboard": [row]} if row else None

    def later(self, uid: int, nid: int, hours: float = 3) -> bool:
        return bool(self.db.x("UPDATE notifications SET remind_at=?, read=0 WHERE id=? AND user_id=?", (time.time() + hours * 3600, nid, uid)))

    async def send_due_reminders(self) -> int:
        n = 0
        for r in self.db.q("SELECT * FROM notifications WHERE remind_at>0 AND remind_at<=?", (time.time(),)):
            self.db.x("UPDATE notifications SET remind_at=0 WHERE id=?", (r["id"],), mark_dirty=False)
            try:
                await self.hub.tg.send_message(r["user_id"], "⏰ תזכורת:\n" + r["text"], **({"reply_markup": self.quick(r["user_id"], 0, r["link"])} if self.quick(r["user_id"], 0, r["link"]) else {}))
                n += 1
            except Exception:  # noqa: BLE001
                pass
        return n

    # ================================================================ the center
    def items(self, uid: int, limit: int = 60) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, kind, text, link, ts, read FROM notifications WHERE user_id=? ORDER BY ts DESC LIMIT ?",
                                            (uid, limit))]

    def unread(self, uid: int) -> int:
        return self.db.one("SELECT COUNT(*) c FROM notifications WHERE user_id=? AND read=0", (uid,))["c"]

    def mark_read(self, uid: int, nid: int | None = None) -> None:
        if nid:
            self.db.x("UPDATE notifications SET read=1 WHERE id=? AND user_id=?", (nid, uid))
        else:
            self.db.x("UPDATE notifications SET read=1 WHERE user_id=?", (uid,))

    # ================================================================ snooze_notifs
    def snooze(self, uid: int, hours: float) -> float:
        if not on("snooze_notifs"):
            raise ValueError("התכונה כבויה כרגע")
        until = time.time() + max(0.0, min(hours, 24 * 30)) * 3600 if hours > 0 else 0
        self.db.meta_set(f"snooze:{uid}", str(until))
        return until

    def snoozed_until(self, uid: int) -> float:
        try:
            t = float(self.db.meta_get(f"snooze:{uid}", "0") or 0)
        except ValueError:
            return 0
        return t if t > time.time() else 0

    # ================================================================ daily_digest_user, resume_reminder
    async def daily(self) -> None:
        from .community import now_il
        now = now_il()
        today = features.today()
        if on("daily_digest_user") and now.hour >= 18 and self.db.meta_get("nt:digestday", "") != today:
            self.db.meta_set("nt:digestday", today)
            new = self.hub.community.new_titles_since(time.time() - 86400, 15)
            if new:
                body = "\n".join(f"• {t['title']}" + (f" ({t['year']})" if t["year"] else "") for t in new[:10])
                for u in self.db.q("SELECT id user_id FROM users WHERE last_seen>? AND id NOT IN (SELECT user_id FROM notif_prefs "
                                   "WHERE (',' || off || ',') LIKE '%,digest,%')", (time.time() - 30 * 86400,)):
                    await self.send(u["user_id"], "digest", f"🗞 חדש היום בקטלוג ({len(new)}):\n{body}")
                    await asyncio.sleep(0.05)
        if on("resume_reminder") and now.hour >= 19 and self.db.meta_get("nt:resumeday", "") != today:
            self.db.meta_set("nt:resumeday", today)
            for uid, mid, title, nxt in self.resume_candidates():
                await self.send(uid, "reminders", f"🍿 עצרת באמצע {title}. הפרק הבא מחכה: {nxt}", link=f"mv_{mid}")
                self.db.x("INSERT OR REPLACE INTO remind_log(user_id,movie_id,ts) VALUES(?,?,?)", (uid, mid, time.time()), mark_dirty=False)

    def resume_candidates(self) -> list[tuple[int, int, str, str]]:
        """users who got an episode 3+ days ago and not the next one (which exists). One reminder a week per user."""
        if not self.db.one("SELECT 1 FROM sqlite_master WHERE name='sent_log'"):
            return []
        out, seen_users = [], set()
        rows = self.db.q("SELECT s.user_id, s.movie_id, MAX(s.ts) ts FROM sent_log s JOIN movies m ON m.id=s.movie_id WHERE m.type='series' "
                         "GROUP BY s.user_id, s.movie_id HAVING MAX(s.ts) < ? AND MAX(s.ts) > ?", (time.time() - 3 * 86400, time.time() - 45 * 86400))
        for r in rows:
            if r["user_id"] in seen_users:
                continue
            last = self.db.one("SELECT MAX(ts) t FROM remind_log WHERE user_id=?", (r["user_id"],))
            if last and last["t"] and time.time() - last["t"] < 7 * 86400:
                continue
            src = self.db.one("SELECT ms.season, ms.episode FROM sent_log s JOIN movie_sources ms ON ms.id=s.source_id WHERE s.user_id=? AND "
                              "s.movie_id=? ORDER BY s.ts DESC LIMIT 1", (r["user_id"], r["movie_id"]))
            if not src:
                continue
            nxt = self.db.one("SELECT season, episode FROM movie_sources WHERE movie_id=? AND (season*1000+episode) > ? ORDER BY season, episode LIMIT 1",
                              (r["movie_id"], src["season"] * 1000 + src["episode"]))
            if not nxt:
                continue
            t = self.db.one("SELECT title FROM movies WHERE id=?", (r["movie_id"],))
            out.append((r["user_id"], r["movie_id"], t["title"] if t else "", f"עונה {nxt['season']} פרק {nxt['episode']}"))
            seen_users.add(r["user_id"])
        return out

    # ================================================================ bot_scheduled_msgs
    def schedule(self, text: str, at: float, target: str = "all", by: int = 0) -> int:
        if not on("bot_scheduled_msgs"):
            raise ValueError("התכונה כבויה כרגע")
        text = text.strip()[:3500]
        if not text:
            raise ValueError("ההודעה ריקה")
        if at < time.time() - 60:
            raise ValueError("הזמן כבר עבר")
        if target != "all" and not re.fullmatch(r"\d{3,15}", target):
            raise ValueError("יעד: all או מספר משתמש")
        return self.db.x("INSERT INTO scheduled_msgs(text,at,target,by) VALUES(?,?,?,?)", (text, at, target, by))

    def scheduled(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM scheduled_msgs ORDER BY at DESC LIMIT 50")]

    def unschedule(self, sid: int) -> None:
        self.db.x("DELETE FROM scheduled_msgs WHERE id=? AND sent=0", (sid,))

    async def send_scheduled(self) -> int:
        n = 0
        for m in self.db.q("SELECT * FROM scheduled_msgs WHERE sent=0 AND at<=?", (time.time(),)):
            self.db.x("UPDATE scheduled_msgs SET sent=-1 WHERE id=?", (m["id"],))
            users = [int(m["target"])] if m["target"] != "all" else [r["id"] for r in self.db.q(
                "SELECT id FROM users WHERE last_seen>?", (time.time() - 90 * 86400,))]
            k = 0
            for u in users:
                k += await self.send(u, "system", m["text"], force=m["target"] != "all")
                await asyncio.sleep(0.05)
            self.db.x("UPDATE scheduled_msgs SET sent=? WHERE id=?", (max(k, 1), m["id"]))
            n += k
        return n

    # ================================================================ support_ticket, report_problem, support_autoreply
    async def open_ticket(self, uid: int, text: str, kind: str = "support", info: dict | None = None) -> dict:
        if kind == "support" and not on("support_ticket"):
            raise ValueError("התכונה כבויה כרגע")
        if kind == "bug" and not on("report_problem"):
            raise ValueError("התכונה כבויה כרגע")
        from .sec import clean_text                       # sanitize_free_text (wave 8)
        text = clean_text(" ".join(str(text).split()))[:2000]
        if len(text) < 3:
            raise ValueError("כתבו כמה מילים")
        now = time.time()
        info_s = json.dumps(info or {}, ensure_ascii=False)[:4000]
        tid = self.db.x("INSERT INTO tickets(user_id,subject,kind,info,ts,updated) VALUES(?,?,?,?,?,?)", (uid, text[:80], kind, info_s, now, now))
        self.db.x("INSERT INTO ticket_msgs(ticket_id,from_admin,text,ts) VALUES(?,?,?,?)", (tid, 0, text, now))
        auto = self.autoreply(text) if on("support_autoreply") else None
        if auto:
            self.db.x("INSERT INTO ticket_msgs(ticket_id,from_admin,text,ts) VALUES(?,?,?,?)", (tid, 2, f"💡 אולי זה עוזר: {auto['q']}\n{auto['a']}", now))
        head = "🐞 דיווח על בעיה" if kind == "bug" else "🎫 פנייה"
        extra = ""
        if info:
            extra = "\n" + " · ".join(f"{k}: {str(v)[:60]}" for k, v in list(info.items())[:5])
        await self.hub.notify_admins(f"{head} #{tid} מ{self.hub.community.display(uid)}:\n{text[:600]}{extra}",
                                     [[{"text": "↩️ תשובה", "callback_data": f"nt:reply:{tid}"}, {"text": "✅ סגירה", "callback_data": f"nt:close:{tid}"}]])
        return {"id": tid, "auto": auto}

    def autoreply(self, text: str) -> dict | None:
        """the FAQ entry with most keyword hits (two at least, or one for a short message)."""
        t = text.lower()
        best, score = None, 0
        for f in self.db.q("SELECT * FROM faq"):
            keys = [k.strip().lower() for k in (f["keys"] or "").split(",") if k.strip()]
            words = [w for w in re.findall(r"\w{3,}", f["q"].lower())]
            s = sum(2 for k in keys if k and k in t) + sum(1 for w in words if w in t)
            if s > score:
                best, score = f, s
        return {"q": best["q"], "a": best["a"]} if best and score >= 2 else None

    def tickets(self, uid: int | None = None, status: str = "") -> list[dict]:
        where, args = [], []
        if uid is not None:
            where.append("user_id=?")
            args.append(uid)
        if status:
            where.append("status=?")
            args.append(status)
        rows = self.db.q("SELECT * FROM tickets" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY updated DESC LIMIT 100", tuple(args))
        return [dict(r, who=self.hub.community.display(r["user_id"])) for r in rows]

    def thread(self, tid: int, uid: int | None = None) -> dict:
        t = self.db.one("SELECT * FROM tickets WHERE id=?" + (" AND user_id=?" if uid is not None else ""), (tid, uid) if uid is not None else (tid,))
        if not t:
            raise ValueError("הפנייה לא נמצאה")
        msgs = [dict(r) for r in self.db.q("SELECT from_admin, text, ts FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,))]
        return {"ticket": dict(t), "messages": msgs}

    async def reply(self, tid: int, text: str, from_admin: bool, uid: int | None = None) -> None:
        t = self.db.one("SELECT * FROM tickets WHERE id=?", (tid,))
        if not t or (uid is not None and not from_admin and t["user_id"] != uid):
            raise ValueError("הפנייה לא נמצאה")
        from .sec import clean_text
        text = clean_text(text.strip())[:2000]
        if not text:
            raise ValueError("ההודעה ריקה")
        now = time.time()
        self.db.x("INSERT INTO ticket_msgs(ticket_id,from_admin,text,ts) VALUES(?,?,?,?)", (tid, 1 if from_admin else 0, text, now))
        self.db.x("UPDATE tickets SET updated=?, status=? WHERE id=?", (now, "answered" if from_admin else "open", tid))
        if from_admin:
            await self.send(t["user_id"], "system", f"💬 תשובה לפנייה #{tid}:\n{text}", force=True,
                            markup={"inline_keyboard": [[{"text": "↩️ להשיב", "callback_data": f"nt:ureply:{tid}"}]]})
        else:
            await self.hub.notify_admins(f"💬 הודעה חדשה בפנייה #{tid} מ{self.hub.community.display(t['user_id'])}:\n{text[:600]}",
                                         [[{"text": "↩️ תשובה", "callback_data": f"nt:reply:{tid}"}]])

    def close(self, tid: int) -> None:
        self.db.x("UPDATE tickets SET status='closed', updated=? WHERE id=?", (time.time(), tid))

    # ================================================================ faq_section
    def faq(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, q, a, keys FROM faq ORDER BY ord, id")]

    def faq_save(self, fid: int | None, q: str, a: str, keys: str = "") -> int:
        q, a = q.strip()[:200], a.strip()[:2000]
        if not q or not a:
            raise ValueError("שאלה ותשובה")
        if fid:
            self.db.x("UPDATE faq SET q=?, a=?, keys=? WHERE id=?", (q, a, keys[:300], fid))
            return fid
        n = self.db.one("SELECT COALESCE(MAX(ord),0)+1 n FROM faq")["n"]
        return self.db.x("INSERT INTO faq(q,a,keys,ord) VALUES(?,?,?,?)", (q, a, keys[:300], n))

    def faq_delete(self, fid: int) -> None:
        self.db.x("DELETE FROM faq WHERE id=?", (fid,))

    # ================================================================ the loop
    async def loop(self) -> None:
        await asyncio.sleep(90)
        while True:
            for fn in (self.send_scheduled, self.send_due_reminders, self.daily):
                try:
                    await fn()
                except Exception as e:  # noqa: BLE001
                    log.warning("notifs %s: %s", fn.__name__, e)
            await asyncio.sleep(60)


def parse_when(s: str) -> float:
    """"2026-12-20 09:30" (Israel time), "+2h", "+30m" -> a timestamp."""
    s = s.strip()
    m = re.fullmatch(r"\+(\d+)\s*([mhd])", s)
    if m:
        return time.time() + int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
    try:
        from zoneinfo import ZoneInfo
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Jerusalem")).timestamp()
    except Exception:  # noqa: BLE001
        raise ValueError("זמן: 2026-12-20 09:30 או +2h") from None
