"""2.39.0 (section ד): a channel of genres - when the bot is added to a channel as an admin who can post.

The admin who added it chooses the genres (✅ all, or several, with pages) and a mode:
  📑 index (default, fast and cheap)  a pinned navigation post + one post per genre with links to its titles, kept up
                                      to date by EDITING (no new messages, so no price in Telegram's sending limit)
  🎞 every title                      a full post for each title (banner, details, files) like the storage, grouped by
                                      genre: a channel has no topics and nothing can be put in the middle, so each genre
                                      starts with a header ("🎭 אקשן · 124 כותרים", the count is edited later), and titles
                                      that arrive later go to a "🆕 חדשים" stream, linked from the pinned index.
Removing the bot from the channel removes the mirror (like groups). Restricted / adult content never goes there.
Callbacks gc:... (admins only).
"""
from __future__ import annotations

import html
import json
import logging
import time
import zlib

from .telegram import TGError

log = logging.getLogger("genre.channel")
PER = 24
POST_MAX = 3900
EXPLAIN_ALL = ("🎞 כל הכותרים: פוסט מלא לכל כותר (פוסטר, פרטים, קבצים), מאורגן לפי ז'אנר.\n"
               "בערוץ אין נושאים ואי אפשר להכניס הודעה באמצע, ולכן כל ז'אנר מתחיל בהודעת כותרת (\"🎭 אקשן · 124 כותרים\", "
               "המספר נערך בהמשך), וכותרים חדשים שמגיעים אחר כך נכנסים לזרם \"🆕 חדשים\" ומופיעים באינדקס המוצמד.\n"
               "זה שולח הרבה הודעות (טלגרם מגבילה ל-20 בדקה לערוץ), ולכן מילוי ראשון של קטלוג גדול לוקח ימים.")
EXPLAIN_INDEX = ("📑 אינדקס: פוסט ניווט מוצמד ופוסט לכל ז'אנר עם קישורים לכותרים. מתעדכן בעריכה בלבד, ולכן מהיר וזול "
                 "ולא תלוי במגבלת השליחה.")


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def _b(text, data):
    return {"text": text, "callback_data": data[:64]}


class GenreChannel:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.dirty: set[int] = set()

    @property
    def vp(self):
        return self.hub.vault_posts

    def mirror(self, cid: int) -> dict | None:
        return next((m for m in self.vp.mirrors() if m["chat_id"] == int(cid)), None)

    def add(self, cid: int, title: str) -> None:
        self.db.x("INSERT OR REPLACE INTO genre_mirrors(chat_id,title,genres,forum,topics,added,ctype,mode) VALUES(?,?,COALESCE("
                  "(SELECT genres FROM genre_mirrors WHERE chat_id=?),'[]'),0,'{}',?,'channel',COALESCE((SELECT mode FROM genre_mirrors "
                  "WHERE chat_id=?),'index'))", (int(cid), title[:80], int(cid), time.time(), int(cid)))

    def remove(self, cid: int) -> None:
        self.db.x("DELETE FROM genre_mirrors WHERE chat_id=?", (int(cid),))
        self.db.x("DELETE FROM vp_queue WHERE tkey=?", (f"m{int(cid)}",))
        self.db.x("DELETE FROM vp_heads WHERE tkey=?", (f"g{int(cid)}",))
        self.db.x("DELETE FROM vp_toc WHERE tkey=?", (f"g{int(cid)}",))

    # ------------------------------------------------------------------ the flow (stores_ui offer -> sc:gx:<cid>)
    async def start(self, uid: int, chat: int, cid: int, title: str) -> None:
        try:
            me = await self.hub.tg.call("getMe")
            m = await self.hub.tg.call("getChatMember", chat_id=cid, user_id=me["id"]) or {}
        except TGError:
            m = {}
        if m.get("status") != "administrator" or not m.get("can_post_messages", False):
            return await self.hub.tg.send_message(chat, "כדי ליצור ערוץ ז'אנרים הבוט צריך להיות מנהל עם הרשאת \"פרסום הודעות\".")
        self.add(cid, title)
        await self.genres_screen(chat, cid)

    async def genres_screen(self, chat: int, cid: int, page: int = 0, edit: int | None = None) -> None:
        from .movies import genres as G
        mr = self.mirror(cid)
        if not mr:
            return
        gids = self.vp.mirror_genres()
        pages = max(1, (len(gids) + PER - 1) // PER)
        page = max(0, min(page, pages - 1))
        chosen = set(mr["genres"])
        rows, row = [], []
        for g in gids[page * PER:(page + 1) * PER]:
            row.append(_b(("✅ " if g in chosen else "") + G.name(g), f"gc:g:{cid}:{g}:{page}"))
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if pages > 1:
            rows.append([_b("⬅️", f"gc:p:{cid}:{max(0, page - 1)}"), _b(f"{page + 1}/{pages}", f"gc:p:{cid}:{page}"),
                         _b("➡️", f"gc:p:{cid}:{min(pages - 1, page + 1)}")])
        rows.append([_b("✅ כולם", f"gc:all:{cid}"), _b("❎ כלום", f"gc:none:{cid}")])
        rows.append([_b("הבא: בחירת מצב ▶️", f"gc:mode:{cid}")])
        text = (f"🎭 ערוץ ז'אנרים «{esc(mr['title'])}»\nאילו ז'אנרים? נבחרו {len(chosen)} מתוך {len(gids)}.")
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup={"inline_keyboard": rows})
                return
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return
        await self.hub.tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})

    async def mode_screen(self, chat: int, cid: int) -> None:
        mr = self.mirror(cid)
        if not mr:
            return
        if not mr["genres"]:
            return await self.hub.tg.send_message(chat, "קודם בחרו לפחות ז'אנר אחד.")
        rows = [[_b("📑 אינדקס (מומלץ)", f"gc:set:{cid}:index")], [_b("🎞 כל הכותרים", f"gc:set:{cid}:all")],
                [_b("‹ חזרה לז'אנרים", f"gc:p:{cid}:0")]]
        await self.hub.tg.send_message(chat, "איזה מצב?\n\n" + EXPLAIN_INDEX + "\n\n" + EXPLAIN_ALL, reply_markup={"inline_keyboard": rows})

    async def confirm_all(self, chat: int, cid: int) -> None:
        mr = self.mirror(cid)
        t = {"key": f"m{cid}", "chat_id": cid, "genres": mr["genres"], "ctype": "channel", "mode": "all", "layout": "stream", "topics": {}}
        n = len(self.vp._wanted_titles(t))
        from .catalog_send import estimate
        est = estimate(self.hub, [m for m in self.vp._wanted_titles(t)])
        rows = [[_b("✅ אישור", f"gc:ok:{cid}:all"), _b("❌ ביטול", f"gc:p:{cid}:0")]]
        await self.hub.tg.send_message(chat, EXPLAIN_ALL + f"\n\n{n:,} כותרים · {est['messages']:,} הודעות · {est['text']}",
                                       reply_markup={"inline_keyboard": rows})

    async def finish(self, uid: int, chat: int, cid: int, mode: str) -> None:
        from .vault_posts import link
        self.db.x("UPDATE genre_mirrors SET mode=? WHERE chat_id=?", (mode, int(cid)))
        mr = self.mirror(cid)
        if mode == "index":
            n = await self.update_index(cid)
            msg = f"📑 «{esc(mr['title'])}» הוא עכשיו ערוץ ז'אנרים (אינדקס): {n} פוסטים, מתעדכנים בעריכה."
        else:                                              # the first fill in the order of "send everything" (ה)
            cs = self.hub.catalog_send
            p = cs.start(f"m{int(cid)}", "genre", chat)
            n = p["total"] if p else 0
            msg = (f"🎞 «{esc(mr['title'])}» הוא עכשיו ערוץ ז'אנרים (כל הכותרים): {n:,} כותרים נשלחים לפי ז'אנר ואותיות, בקצב של טלגרם. "
                   "ההתקדמות בהודעה נפרדת (⏸ / ▶️ / ❌).")
        await self.hub.tg.send_message(chat, msg + f"\n{link(cid, 0, 1)}", disable_web_page_preview=True)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        cid = int(p[2]) if len(p) > 2 and p[2].lstrip("-").isdigit() else 0
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        if act == "g" and len(p) > 3:
            mr = self.mirror(cid)
            if mr:
                g = int(p[3])
                gs = set(mr["genres"])
                gs = gs - {g} if g in gs else gs | {g}
                self.vp.set_mirror_genres(cid, sorted(gs))
            return await self.genres_screen(chat, cid, int(p[4]) if len(p) > 4 and p[4].isdigit() else 0, edit=msg_id)
        if act == "p":
            return await self.genres_screen(chat, cid, int(p[3]) if len(p) > 3 and p[3].isdigit() else 0, edit=msg_id)
        if act in ("all", "none"):
            self.vp.set_mirror_genres(cid, self.vp.mirror_genres() if act == "all" else [])
            return await self.genres_screen(chat, cid, edit=msg_id)
        if act == "mode":
            return await self.mode_screen(chat, cid)
        if act == "set" and len(p) > 3:
            if p[3] == "all":
                return await self.confirm_all(chat, cid)
            return await self.finish(uid, chat, cid, "index")
        if act == "ok" and len(p) > 3:
            return await self.finish(uid, chat, cid, p[3])

    # ------------------------------------------------------------------ the index (edits only)
    async def _link_of(self, mid: int) -> str:
        bot = await self.hub.bot_username()
        return f"https://t.me/{bot}?start=mv_{mid}" if bot else ""

    def index_pages(self, mr: dict, bot: str) -> dict[int, list[str]]:
        """genre -> the text of its post(s): titles א–ת, then A–Z, each one a link to it in the bot."""
        from .movies import genres as G
        from .vp_stream import sort_name
        from . import vp_format as F
        t = {"key": f"m{mr['chat_id']}", "chat_id": mr["chat_id"], "genres": mr["genres"], "ctype": "channel", "topics": {}}
        out: dict[int, list[str]] = {}
        for g in mr["genres"]:
            rows = self.db.q("SELECT m.id, m.title, m.year, m.type FROM movies m JOIN movie_genres x ON x.movie_id=m.id "
                             "WHERE x.genre=? AND m.hidden=0", (g,))
            rows = [r for r in rows if self.vp.wants(t, r["id"])]
            rows.sort(key=lambda r: sort_name(r["title"] or ""))
            pages, cur = [], f"🎭 <b>{esc(G.name(g))}</b> · {len(rows):,} כותרים"
            for r in rows:
                icon = "📺" if r["type"] == "series" else "🎬"
                line = (f'{icon} <a href="https://t.me/{bot}?start=mv_{r["id"]}">{esc((r["title"] or "")[:50])}</a>' if bot
                        else f"{icon} {esc((r['title'] or '')[:50])}") + (f" ({r['year']})" if r["year"] else "")
                if F.visible_len(cur) + F.visible_len(line) + 1 > POST_MAX:
                    pages.append(cur)
                    cur = f"🎭 <b>{esc(G.name(g))}</b> (המשך)"
                cur += "\n" + line
            pages.append(cur)
            out[g] = pages
        return out

    async def update_index(self, cid: int) -> int:
        """Edits every genre post (sends only the ones that do not exist yet), then the pinned navigation. -> posts."""
        from .movies import genres as G
        from .vault_posts import link
        mr = self.mirror(cid)
        if not mr or mr.get("mode") != "index":
            return 0
        tkey = f"g{int(cid)}"
        bot = await self.hub.bot_username()
        pages = self.index_pages(mr, bot or "")
        n = 0
        nav = ["📑 <b>ניווט</b>"]
        for g, texts in pages.items():
            for i, text in enumerate(texts):
                label = f"{g}:{i}"
                r = self.db.one("SELECT msg_id, count FROM vp_heads WHERE tkey=? AND label=?", (tkey, label))
                sig = zlib.crc32(text.encode()) & 0x7FFFFFFF
                if r and r["count"] == sig:
                    mid = r["msg_id"]
                else:
                    mid = await self._put(cid, r["msg_id"] if r else 0, text)
                    self.db.x("INSERT OR REPLACE INTO vp_heads(tkey,label,msg_id,count) VALUES(?,?,?,?)", (tkey, label, mid, sig),
                              mark_dirty=False)
                    n += 1
                if i == 0 and mid:
                    nav.append(f'• <a href="{link(cid, 0, mid)}">{esc(G.name(g))}</a>')
        r = self.db.one("SELECT msg_ids FROM vp_toc WHERE tkey=?", (tkey,))
        ids = json.loads(r["msg_ids"]) if r else []
        text = "\n".join(nav)
        mid = await self._put(cid, ids[0] if ids else 0, text)
        if mid and not ids:
            try:
                await self.hub.tg.call("pinChatMessage", chat_id=cid, message_id=mid, disable_notification=True)
            except TGError as e:
                log.info("index pin: %s", e)
        self.db.x("INSERT OR REPLACE INTO vp_toc(tkey,msg_ids,sig,updated) VALUES(?,?,?,?)", (tkey, json.dumps([mid]), "", time.time()),
                  mark_dirty=False)
        return n + 1

    async def _put(self, cid: int, msg_id: int, text: str) -> int:
        tg = self.hub.tg
        if msg_id:
            try:
                await tg.call("editMessageText", chat_id=cid, message_id=msg_id, text=text, parse_mode="HTML",
                              disable_web_page_preview=True)
                return msg_id
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return msg_id
                log.info("index edit: %s", e)
        m = await self.vp.send(cid, "sendMessage", text=text, parse_mode="HTML", disable_web_page_preview=True, disable_notification=True)
        return int((m or {}).get("message_id") or 0)

    async def refresh_all(self) -> int:
        n = 0
        for mr in self.vp.mirrors():
            if mr.get("ctype") == "channel" and mr.get("mode") == "index" and mr["genres"]:
                try:
                    n += await self.update_index(mr["chat_id"])
                except TGError as e:
                    log.info("index %s: %s", mr["chat_id"], e)
        return n
