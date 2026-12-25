"""2.43.0 added_digest: "🍿 נוספו N סרטים וסדרות" in 📣 of the storage group.

The titles that got into the main storage since the last time (a title is listed once, the first time it is there - a
post rebuilt later is not "new" again), 🎬 for a movie and 📺 for a series, with the year.
* A whole title is told at once ("מיד", the default): it is added to the day's message, which is edited in place (a new
  message every day, and a new part after 60 lines). Or, when chosen: once a day, every 6 hours, after every full scan.
* A title that is not whole yet (a series with a missing episode, a movie with a missing part) waits until it is, and
  then it is told like any other. "📤 שלח עכשיו" tells the ones that are still waiting, as they are.
Chosen with 🍿 מה נוסף on the pinned panel, or /added.
The first time, everything that was already in the storage a day ago counts as told.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("hub.added")

KEY = "added_digest"
MODES = {"now": "מיד", "day": "פעם ביום", "6h": "כל 6 שעות", "scan": "אחרי כל סריקה"}
SCHEMA = "CREATE TABLE IF NOT EXISTS added_seen(movie_id INTEGER PRIMARY KEY, at REAL NOT NULL);"
PER_MSG = 60
EVERY = 120


class AddedDigest:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.lock = asyncio.Lock()

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    def mode(self) -> str:
        m = self.db.meta_get("added:mode", "") or "now"
        return m if m in MODES else "now"

    def set_mode(self, m: str) -> str:
        if m not in MODES:
            raise ValueError("בחירה לא מוכרת")
        self.db.meta_set("added:mode", m)
        return m

    # ------------------------------------------------------------------ what is new
    def _seed(self) -> None:
        """The first time: what was in the storage a day ago counts as already told."""
        if self.db.meta_get("added:seeded", ""):
            return
        self.db.x("INSERT OR IGNORE INTO added_seen(movie_id,at) SELECT p.movie_id, ? FROM vp_posts p JOIN movies m ON m.id=p.movie_id "
                  "WHERE p.tkey='v' AND p.movie_id>0 AND m.added<?", (time.time(), time.time() - 86400), mark_dirty=False)
        self.db.meta_set("added:seeded", str(time.time()))

    def pending(self) -> list[dict]:
        """Titles with a file in the main storage that were never told (newest first), each with whole: True/False."""
        self._seed()
        rows = [dict(r) for r in self.db.q(
            "SELECT DISTINCT m.id, m.title, m.year, m.type FROM vp_files f JOIN movies m ON m.id=f.movie_id "
            "WHERE f.tkey='v' AND m.hidden=0 AND m.id NOT IN (SELECT movie_id FROM added_seen) ORDER BY m.added DESC")]
        for r in rows:
            r["whole"] = self.whole(r)
        return rows

    def whole(self, it: dict) -> bool:
        """A series with every episode that was on the air; a movie with every part (1..the last one)."""
        if it["type"] == "series":
            sx = getattr(self.hub, "seasons", None)
            st = sx.status(it["id"]) if sx is not None else None
            return not st or st["state"] != "missing"
        parts = {int(r["part"]) for r in self.db.q("SELECT DISTINCT part FROM movie_sources WHERE movie_id=? AND part>0", (it["id"],))}
        return not parts or parts == set(range(1, max(parts) + 1))

    @staticmethod
    def line(it: dict) -> str:
        return (f"{'📺' if it['type'] == 'series' else '🎬'} {it['title']}" + (f" ({it['year']})" if it["year"] else "")
                + ("" if it.get("whole", True) else " · עוד לא מלא"))

    @classmethod
    def render(cls, items: list[dict]) -> list[str]:
        n = len(items)
        head = f"🍿 נוספו {n:,} סרטים וסדרות" if n != 1 else "🍿 נוסף כותר אחד"
        lines = [cls.line(it) for it in items]
        out = []
        for i in range(0, len(lines), PER_MSG):
            part = lines[i:i + PER_MSG]
            out.append((head if i == 0 else head + " · המשך") + "\n\n" + "\n".join(part))
        return out

    def _mark(self, items: list[dict]) -> None:
        now = time.time()
        with self.db.batch():
            for it in items:
                self.db.x("INSERT OR IGNORE INTO added_seen(movie_id,at) VALUES(?,?)", (it["id"], now), mark_dirty=False)
        self.db.meta_set("added:last", str(now))

    async def send(self, force: bool = False, waiting: bool = False) -> int:
        """The whole new titles in one message (waiting=True: the ones that are not whole yet). -> how many."""
        if not (self.on() or force):
            return 0
        v = getattr(self.hub, "vault", None)
        if v is None or not v.ready():
            return 0
        async with self.lock:
            items = [it for it in await asyncio.to_thread(self.pending) if it["whole"] != waiting]
            if not items:
                return 0
            for text in self.render(items):
                await v.news(text[:4000])
            self._mark(items)
            return len(items)

    async def live(self) -> int:
        """"מיד": the whole new titles join today's message (edited in place; a new one each day / every 60 lines)."""
        import json
        v = getattr(self.hub, "vault", None)
        if not self.on() or v is None or not v.ready():
            return 0
        async with self.lock:
            items = [it for it in await asyncio.to_thread(self.pending) if it["whole"]]
            if not items:
                return 0
            day = features.today()
            try:
                st = json.loads(self.db.meta_get("added:live", "") or "{}")
            except ValueError:
                st = {}
            if st.get("day") != day:
                st = {"day": day, "part": 0, "lines": [], "n": 0}
            for it in items:
                if len(st["lines"]) >= PER_MSG:
                    st = {"day": day, "part": st["part"] + 1, "lines": [], "n": st["n"]}
                st["lines"].append(self.line(it))
                st["n"] += 1
            n = st["n"]
            head = f"🍿 נוספו היום {n:,} סרטים וסדרות" if n != 1 else "🍿 נוסף היום כותר אחד"
            if st["part"]:
                head += f" · חלק {st['part'] + 1}"
            await v.news((head + "\n\n" + "\n".join(st["lines"]))[:4000], key=f"added:{day}:{st['part']}")
            self.db.meta_set("added:live", json.dumps(st, ensure_ascii=False))
            self._mark(items)
            return len(items)

    # ------------------------------------------------------------------ when
    def due(self) -> bool:
        m = self.mode()
        if m == "now":
            return True
        last = float(self.db.meta_get("added:last", "0") or 0)
        if m == "6h":
            return time.time() - last >= 6 * 3600
        if m == "day":
            from . import adv
            now = adv._now_il()
            return now.hour >= 9 and self.db.meta_get("added:day", "") != features.today()
        return False                                           # "scan": after_scan() sends it

    async def after_scan(self) -> None:
        if self.on() and self.mode() == "scan":
            await self.send()

    async def loop(self) -> None:
        await asyncio.sleep(200)
        while True:
            try:
                if self.on() and self.due():
                    if self.mode() == "now":
                        await self.live()
                    else:
                        if self.mode() == "day":
                            self.db.meta_set("added:day", features.today())
                        await self.send()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("added digest: %s", e)
            await asyncio.sleep(EVERY)

    # ------------------------------------------------------------------ 🍿 מה נוסף
    def screen(self) -> tuple[str, dict]:
        pend = self.pending()
        wait = sum(1 for it in pend if not it["whole"])
        ready = len(pend) - wait
        m = self.mode()
        last = float(self.db.meta_get("added:last", "0") or 0)
        when = time.strftime("%d/%m %H:%M", time.localtime(last)) if last else "עוד לא"
        text = (f"🍿 מה נוסף למחסן\n\nכותרים מלאים שעוד לא בהודעה: {ready:,}\n"
                f"כותרים שמחכים עד שיהיו מלאים: {wait:,}\nההודעה האחרונה: {when}\nכותר מלא נשלח ל-📣: {MODES[m]}")
        kb = [[{"text": f"📤 שלח עכשיו את אלה שמחכים ({wait:,})", "callback_data": "ag:now"}]]
        kb.append([{"text": ("✓ " if k == m else "") + label, "callback_data": f"ag:m:{k}"} for k, label in list(MODES.items())[:2]])
        kb.append([{"text": ("✓ " if k == m else "") + label, "callback_data": f"ag:m:{k}"} for k, label in list(MODES.items())[2:]])
        return text, {"inline_keyboard": kb}

    async def show(self, chat: int, edit: int | None = None) -> None:
        text, kb = await asyncio.to_thread(self.screen)
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup=kb)
                return
            except Exception:  # noqa: BLE001
                pass
        await self.hub.tg.send_message(chat, text, reply_markup=kb)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט.")
            return
        p = data.split(":")
        if p[1] == "menu":                                     # from the pinned panel: the screen goes to the admin privately
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="שלחתי לך בפרטי")
            await self.show(uid)
            return
        if p[1] == "now":                                     # the titles that are still not whole, as they are
            n = await self.send(force=True, waiting=True)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"✅ נשלחו {n:,} כותרים ל-📣" if n else "אין משהו חדש")
        elif p[1] == "m" and len(p) > 2 and p[2] in MODES:
            self.set_mode(p[2])
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"✓ {MODES[p[2]]}")
        else:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        await self.show(chat, edit=msg_id)
