"""2.39.0 (section ה): "📤 שלח את כל הקטלוג" to a target (a genre group / channel, the storage, the adult vault).

The order (switchable):
  🎬 movies first, then 📺 series; inside each, by genre in the ORDER of genres.py; inside a genre א–ת, then A–Z.
  Every title appears ONCE, under its main genre (the first of its genres in that order) - the other genres find it
  through its hashtags (#אקשן #מתח). Other orders: by year (newest first), by rating, by date added.
The posts are the same as everywhere (section ח): banner, caption, seasons, collections, the quality order.

Running: the titles go into vp_queue in that order (prio -1 and a position, so the regular background queue never
takes them out of order); one runner per target, targets in parallel (each chat has its own limit, the bot about 30
messages a second in all); resumes after a restart; ⏸ / ▶️ / ❌; a progress card every 3 seconds; what was already
sent (vp_posts) is skipped; adult titles are skipped unless the target is the adult vault, and the count is reported.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .movies import genres as G
from .movies.fastpool import human_secs
from .telegram import TGError

log = logging.getLogger("catalog.send")

SCHEMA = """
CREATE TABLE IF NOT EXISTS send_plans(
  tkey TEXT PRIMARY KEY,
  sort TEXT NOT NULL DEFAULT 'genre',
  state TEXT NOT NULL DEFAULT 'running',     -- running | paused | done | cancelled
  total INTEGER NOT NULL DEFAULT 0,
  done INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,        -- already there
  adult INTEGER NOT NULL DEFAULT 0,          -- adult titles skipped (or routed to the vault)
  chat INTEGER NOT NULL DEFAULT 0,           -- the admin's chat (the progress card)
  card INTEGER NOT NULL DEFAULT 0,
  started REAL NOT NULL DEFAULT 0,
  updated REAL NOT NULL DEFAULT 0
);
"""
SORTS = {"genre": "לפי ז'אנר ואותיות", "year": "לפי שנה (חדש קודם)", "rating": "לפי דירוג", "new": "נוספו לאחרונה"}
GAP = 3.1                    # seconds a message to one chat (Telegram: about 20 a minute to a group / channel)
PRIO = -1


def sort_name(title: str):
    from .vp_stream import sort_name as sn
    return sn(title)


def primary_genre(gids: list[int], allowed: list[int] | None = None) -> int:
    order = list(G.ORDER) + sorted(g for g in G.ALL_TMDB if g not in G.ORDER)
    pool = [g for g in gids if (allowed is None or g in allowed) and g not in G.ADULT_IDS and g != G.ADULT_ID]
    for g in order:
        if g in pool:
            return g
    return sorted(pool)[0] if pool else 0


def ordered(db, mids: list[int], sort: str = "genre", allowed: list[int] | None = None) -> list[int]:
    if not mids:
        return []
    rows = {}
    for i in range(0, len(mids), 500):
        part = mids[i:i + 500]
        for r in db.q(f"SELECT id, type, title, year, rating, added FROM movies WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
            rows[r["id"]] = dict(r)
    gmap: dict[int, list[int]] = {}
    for i in range(0, len(mids), 500):
        part = mids[i:i + 500]
        for r in db.q(f"SELECT movie_id, genre FROM movie_genres WHERE movie_id IN ({','.join('?' * len(part))})", tuple(part)):
            gmap.setdefault(r["movie_id"], []).append(r["genre"])
    order = list(G.ORDER) + sorted(g for g in G.ALL_TMDB if g not in G.ORDER) + sorted(G.CUSTOM)
    pos = {g: i for i, g in enumerate(order)}

    def key(mid):
        r = rows.get(mid) or {"type": "movie", "title": "", "year": 0, "rating": 0, "added": 0}
        part = 0 if r["type"] == "movie" else 1
        if sort == "year":
            return (part, -(r["year"] or 0), sort_name(r["title"]))
        if sort == "rating":
            return (part, -(r["rating"] or 0), sort_name(r["title"]))
        if sort == "new":
            return (part, -(r["added"] or 0))
        g = primary_genre(gmap.get(mid, []), allowed)
        return (part, pos.get(g, 10_000) if g else 20_000, sort_name(r["title"]))
    return sorted((m for m in mids if m in rows), key=key)


def estimate(hub, mids: list[int], forum: bool = False) -> dict:
    """Messages and real time at Telegram's pace: a banner per title (and per movie of a collection), a season header
    per season, one message per file, sometimes the overview. 20 a minute per chat."""
    db = hub.db
    n_files = n_seasons = 0
    for i in range(0, len(mids), 500):
        part = mids[i:i + 500]
        if not part:
            continue
        marks = ",".join("?" * len(part))
        n_files += db.one(f"SELECT COUNT(*) c FROM movie_sources WHERE movie_id IN ({marks})", tuple(part))["c"]
        n_seasons += db.one(f"SELECT COUNT(*) c FROM (SELECT DISTINCT movie_id, season FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                            f"WHERE m.type='series' AND s.movie_id IN ({marks}))", tuple(part))["c"]
    msgs = len(mids) + n_seasons + n_files
    secs = msgs * GAP
    text = f"בקצב של טלגרם (20 הודעות בדקה): בערך {human_secs(secs)}"
    if not forum and n_files:
        text += ("\n(עם copyMessages - עד 100 קבצים בקריאה אחת - זה יכול להיות מהיר יותר, אבל טלגרם לא מפרסמת אם המגבלה נספרת "
                 "לפי קריאה או לפי הודעה; ההערכה כאן לפי הודעה, הזמן האמיתי מחושב תוך כדי)")
    return {"titles": len(mids), "files": n_files, "messages": msgs, "seconds": secs, "text": text}


class CatalogSend:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.tasks: dict[str, asyncio.Task] = {}
        self.rate: dict[str, tuple[float, int]] = {}

    @property
    def vp(self):
        return self.hub.vault_posts

    def plan(self, tkey: str) -> dict | None:
        r = self.db.one("SELECT * FROM send_plans WHERE tkey=?", (tkey,))
        return dict(r) if r else None

    def candidates(self, tkey: str) -> tuple[list[int], int]:
        """(titles to send, adult titles skipped)."""
        t = self.vp.target(tkey)
        if t is None:
            return [], 0
        ad = getattr(self.hub, "adult", None)
        adult = ad.adult_ids() if ad is not None else set()
        ids = [r["id"] for r in self.db.q("SELECT DISTINCT m.id FROM movies m JOIN movie_sources s ON s.movie_id=m.id WHERE m.hidden=0")]
        out, skipped_adult = [], 0
        for mid in ids:
            if tkey != "a" and mid in adult:
                skipped_adult += 1
                continue
            if self.vp.wants(t, mid):
                out.append(mid)
        return out, skipped_adult

    def preview(self, tkey: str, sort: str = "genre") -> dict:
        mids, adult = self.candidates(tkey)
        done = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=?", (tkey,))}
        todo = [m for m in mids if m not in done]
        t = self.vp.target(tkey) or {}
        est = estimate(self.hub, todo, forum=bool(t.get("topics")))
        ad = getattr(self.hub, "adult", None)
        routed = "נשלחים למחסן שלך" if ad is not None and ad.vault() and tkey != "a" else "מדולגים (אין מחסן)"
        return {**est, "already": len(mids) - len(todo), "adult": adult, "adult_route": routed, "sort": sort}

    def start(self, tkey: str, sort: str = "genre", chat: int = 0) -> dict:
        """The plan goes into vp_queue in order; the runner starts. -> the plan."""
        mids, adult = self.candidates(tkey)
        t = self.vp.target(tkey) or {}
        allowed = t.get("genres") or None
        done = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM vp_posts WHERE tkey=?", (tkey,))}
        todo = [m for m in ordered(self.db, mids, sort, allowed) if m not in done]
        now = time.time()
        with self.db.batch():
            self.db.x("DELETE FROM vp_queue WHERE tkey=? AND prio=?", (tkey, PRIO), mark_dirty=False)
            for i, mid in enumerate(todo, 1):
                self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added,pos) VALUES(?,?,?,?,?) ON CONFLICT(tkey,movie_id) DO UPDATE "
                          "SET prio=excluded.prio, pos=excluded.pos", (tkey, mid, PRIO, now, i), mark_dirty=False)
            self.db.x("INSERT OR REPLACE INTO send_plans(tkey,sort,state,total,done,skipped,adult,chat,card,started,updated) "
                      "VALUES(?,?,?,?,?,?,?,?,0,?,?)", (tkey, sort, "running", len(todo), 0, len(mids) - len(todo), adult, chat, now, now))
        self._run(tkey)
        return self.plan(tkey)

    def set_state(self, tkey: str, state: str) -> None:
        self.db.x("UPDATE send_plans SET state=?, updated=? WHERE tkey=?", (state, time.time(), tkey))
        if state == "cancelled":
            self.db.x("DELETE FROM vp_queue WHERE tkey=? AND prio=?", (tkey, PRIO), mark_dirty=False)
            t = self.tasks.pop(tkey, None)
            if t is not None and not t.done():
                t.cancel()
        if state == "running":
            self._run(tkey)

    def _run(self, tkey: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        t = self.tasks.get(tkey)
        if t is None or t.done():
            self.tasks[tkey] = loop.create_task(self.runner(tkey))

    def resume_all(self) -> int:
        """After a restart: every plan that was running goes on."""
        n = 0
        for r in self.db.q("SELECT tkey FROM send_plans WHERE state='running'"):
            self._run(r["tkey"])
            n += 1
        return n

    def left(self, tkey: str) -> int:
        return self.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey=? AND prio=?", (tkey, PRIO))["c"]

    async def runner(self, tkey: str, max_titles: int | None = None) -> int:
        n = 0
        t0 = time.monotonic()
        last_card = 0.0
        while True:
            p = self.plan(tkey)
            if not p or p["state"] != "running":
                break
            row = self.db.one("SELECT movie_id FROM vp_queue WHERE tkey=? AND prio=? ORDER BY pos LIMIT 1", (tkey, PRIO))
            if not row:
                self.db.x("UPDATE send_plans SET state='done', updated=? WHERE tkey=?", (time.time(), tkey))
                if tkey.startswith("m"):                     # a genre channel: from now on new titles go to "🆕 חדשים"
                    self.db.meta_set(f"gc:filled:{tkey[1:]}", str(time.time()))
                break
            mid = row["movie_id"]
            try:
                await self.vp.place_title(tkey, mid, bridge=True)
            except TGError as e:
                if e.code == 429 and e.retry_after:
                    await asyncio.sleep(e.retry_after + 0.5)     # exactly as long as Telegram asked; the title stays
                    continue
                log.info("send all %s/%s: %s", tkey, mid, e)
            except Exception as e:  # noqa: BLE001 - one title never stops the whole send
                log.info("send all %s/%s: %s", tkey, mid, e)
            self.db.x("DELETE FROM vp_queue WHERE tkey=? AND movie_id=? AND prio=?", (tkey, mid, PRIO), mark_dirty=False)
            self.db.x("UPDATE send_plans SET done=done+1, updated=? WHERE tkey=?", (time.time(), tkey), mark_dirty=False)
            n += 1
            self.rate[tkey] = (time.monotonic() - t0, n)
            if time.monotonic() - last_card >= 3:
                last_card = time.monotonic()
                await self.card(tkey)
            if n % 25 == 0:
                try:
                    t = self.vp.target(tkey)
                    if t is not None:
                        await self.vp.update_toc(t)
                except TGError as e:
                    log.info("send all toc: %s", e)
            if max_titles and n >= max_titles:
                break
        t = self.vp.target(tkey)
        if t is not None:
            try:
                await self.vp.update_toc(t)
            except TGError as e:
                log.info("send all toc: %s", e)
        await self.card(tkey)
        return n

    def text(self, tkey: str) -> str:
        p = self.plan(tkey) or {}
        total, done = p.get("total", 0), p.get("done", 0)
        pct = int(done * 100 / total) if total else 100
        el, n = self.rate.get(tkey, (0.0, 0))
        eta = ((total - done) * el / n) if n and el else (total - done) * GAP * 3
        icon = {"running": "📤", "paused": "⏸", "done": "✅", "cancelled": "❌"}.get(p.get("state"), "📤")
        lines = [f"{icon} שליחת הקטלוג · {SORTS.get(p.get('sort'), '')}",
                 f"{done:,}/{total:,} כותרים ({pct}%) · נותרו {max(0, total - done):,}"]
        if p.get("state") == "running" and total > done:
            lines.append(f"⏱ נותרו בערך {human_secs(eta)}")
        if p.get("skipped"):
            lines.append(f"⏭ {p['skipped']:,} כבר היו שם")
        if p.get("adult"):
            ad = getattr(self.hub, "adult", None)
            lines.append(f"🔞 {p['adult']:,} כותרים מבוגרים " + ("נשלחים למחסן שלך" if ad is not None and ad.vault() else "דולגו · אין מחסן"))
        return "\n".join(lines)

    def markup(self, tkey: str) -> dict:
        p = self.plan(tkey) or {}
        st = p.get("state")
        rows = []
        if st == "running":
            rows.append([{"text": "⏸ השהיה", "callback_data": f"sa:pause:{tkey}"}, {"text": "❌ ביטול", "callback_data": f"sa:cancel:{tkey}"}])
        elif st == "paused":
            rows.append([{"text": "▶️ המשך", "callback_data": f"sa:resume:{tkey}"}, {"text": "❌ ביטול", "callback_data": f"sa:cancel:{tkey}"}])
        return {"inline_keyboard": rows}

    async def card(self, tkey: str) -> None:
        p = self.plan(tkey)
        if not p or not p["chat"]:
            return
        tg = self.hub.tg
        text, kb = self.text(tkey), self.markup(tkey)
        try:
            if p["card"]:
                await tg.call("editMessageText", chat_id=p["chat"], message_id=p["card"], text=text, reply_markup=kb)
                return
        except TGError as e:
            if "not modified" in (e.description or ""):
                return
        try:
            m = await tg.send_message(p["chat"], text, reply_markup=kb)
            self.db.x("UPDATE send_plans SET card=? WHERE tkey=?", (int((m or {}).get("message_id") or 0), tkey), mark_dirty=False)
        except TGError as e:
            log.info("send card: %s", e)

    # ------------------------------------------------------------------ buttons (sa:)
    async def callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act, tkey = (p[1] if len(p) > 1 else ""), (p[2] if len(p) > 2 else "")
        if tkey == "a":
            ad = getattr(self.hub, "adult", None)
            from .movies.adult import visible
            if ad is None or not visible(getattr(self.hub.bot_ref, "_from", None) or {}):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="אין הרשאה", show_alert=True)
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        if self.vp.target(tkey) is None:
            return await tg.send_message(chat, "היעד לא מוגדר.")
        if act in ("ask", "sort"):
            sort = p[3] if act == "sort" and len(p) > 3 and p[3] in SORTS else "genre"
            pv = self.preview(tkey, sort)
            rows = [[{"text": ("✅ " if s == sort else "") + name, "callback_data": f"sa:sort:{tkey}:{s}"}] for s, name in SORTS.items()]
            rows.append([{"text": "📤 התחל", "callback_data": f"sa:go:{tkey}:{sort}"}, {"text": "❌ ביטול", "callback_data": "sa:no:-"}])
            text = (f"📤 לשלוח את כל הקטלוג?\n{pv['titles']:,} כותרים · {pv['files']:,} קבצים · {pv['messages']:,} הודעות\n{pv['text']}"
                    + (f"\n⏭ {pv['already']:,} כבר שם" if pv["already"] else "")
                    + (f"\n🔞 {pv['adult']:,} כותרים מבוגרים {pv['adult_route']}" if pv["adult"] else "")
                    + "\n\nסדר: קודם סרטים ואחר כך סדרות, לפי ז'אנר ואז א–ת ו-A–Z. כל כותר פעם אחת, בז'אנר הראשי שלו (השאר באשטגים).")
            return await tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})
        if act == "go":
            sort = p[3] if len(p) > 3 and p[3] in SORTS else "genre"
            self.start(tkey, sort, chat)
            return await self.card(tkey)
        if act in ("pause", "resume", "cancel"):
            self.set_state(tkey, {"pause": "paused", "resume": "running", "cancel": "cancelled"}[act])
            return await self.card(tkey)
