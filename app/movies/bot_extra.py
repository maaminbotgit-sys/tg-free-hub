"""Wave 4 in the bot: next episode, whole season, my list / follow, a picture card to share, inline sharing,
/mylist /request /sent /kids. Callback data: mvq:<movie>:<season> (season), mvk:<movie>:<kind> (mark),
mvc:<movie> (card)."""
from __future__ import annotations

import asyncio
import re

from .. import features
from .personal import MARKS


def _b(text, data):
    return {"text": text, "callback_data": data}


class MoviesBotExtra:
    def __init__(self, bot):
        self.bot = bot
        self.hub = bot.hub

    @property
    def p(self):
        return self.hub.movies.personal

    async def after_send(self, uid: int, chat: int, source_id: int) -> None:
        """next_episode_btn and send_whole_season under a sent episode; 2.33.0 watch_button: ▶️ watch in the app."""
        rows = []
        if features.on("watch_button") and features.on("stream_api") and chat == uid and self.hub.s.public_url:
            rows.append([{"text": "▶️ צפייה בלי להוריד", "web_app": {"url": f"{self.hub.s.public_url}/movies.html#play={source_id}"}}])
        if features.on("next_episode_btn"):
            nxt = self.p.next_episode(source_id)
            if nxt:
                rows.append([_b(f"▶️ הפרק הבא: עונה {nxt['season']} פרק {nxt['episode']}", f"mvs:{nxt['id']}")])
        if features.on("send_whole_season"):
            s = self.hub.db.one("SELECT movie_id, season, episode FROM movie_sources WHERE id=?", (source_id,))
            if s and s["episode"]:
                rows.append([_b(f"📥 כל עונה {s['season']}", f"mvq:{s['movie_id']}:{s['season']}")])
        if rows:
            await self.hub.tg.send_message(chat, "מה הלאה?", reply_markup={"inline_keyboard": rows})

    def rename_row(self, uid: int, it: dict) -> list:
        """2.33.0 rename_report: "🚩 לא תואם / ✏️ שינוי שם" on a title's card."""
        if not features.on("rename_report"):
            return []
        label = "✏️ שינוי שם" if self.hub.is_admin(uid) else "🚩 לא תואם? הציעו שם"
        return [[_b(label, f"mvr:{it['id']}")]]

    async def rename_typed(self, uid: int, chat: int, mid: int, text: str) -> None:
        from ..stream import StreamError
        try:
            r = self.hub.streamer.rename(uid, mid, text)
        except StreamError as e:
            return await self.hub.tg.send_message(chat, f"❌ {e}")
        if r["applied"]:
            await self.hub.tg.send_message(chat, f"✅ השם שונה ל«{text.strip()[:200]}». השינוי נשמר גם כשהקטלוג נבנה מחדש.",
                                           reply_markup={"inline_keyboard": [[_b("↩️ ביטול השינוי", f"mvr:{mid}:undo")]]})
        else:
            await self.hub.tg.send_message(chat, "✅ תודה! ההצעה נשלחה למנהלים לבדיקה.")

    def item_rows(self, uid: int, it: dict) -> list:
        rows, r = [], []
        marks = self.p.marks_of(uid, it["id"])
        if "list" in marks:
            r.append(_b("❤️ ברשימה" if marks["list"] else "🤍 לרשימה", f"mvk:{it['id']}:list"))
        if "follow" in marks and it["type"] == "series":
            r.append(_b("🔔 עוקב" if marks["follow"] else "🔕 מעקב", f"mvk:{it['id']}:follow"))
        if r:
            rows.append(r)
        r = []
        if features.on("share_card_image"):
            r.append(_b("🖼 כרטיס לשיתוף", f"mvc:{it['id']}"))
        if features.on("share_link") or features.on("copy_link_btn"):
            r.append({"text": "🔗 שיתוף", "switch_inline_query": it["title"]} if features.on("inline_share")
                     else _b("🔗 קישור", f"mvc:{it['id']}:link"))
        if r:
            rows.append(r)
        cmb = getattr(self.bot, "cmb", None)
        if cmb:
            rows += cmb.title_rows(uid, it["id"])        # wave 6: 🍿 watch together, 💌 recommend
        return rows

    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        kind, _, arg = data.partition(":")
        tg = self.hub.tg
        if kind == "mvr":                         # 2.33.0: ✏️ / 🚩
            mid, _, act = arg.partition(":")
            if not features.on("rename_report"):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="התכונה כבויה כרגע")
            rs = getattr(self.hub, "restrict", None)
            if rs is not None and not rs.visible(int(mid), uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הכותר לא נמצא")
            if act == "undo":
                from ..stream import StreamError
                try:
                    r = self.hub.streamer.undo_rename(uid, int(mid))
                except StreamError as e:
                    return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=str(e))
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="↩️ בוטל")
                return await tg.send_message(chat, f"↩️ השם חזר ל«{r['title']}».")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            self.bot.pending[uid] = f"mv_rename:{int(mid)}"
            ask = ("✏️ כתבו את השם הנכון לכותר:" if self.hub.is_admin(uid)
                   else "🚩 מה השם הנכון של הכותר? כתבו אותו, וההצעה תעבור לבדיקה של המנהלים:")
            return await tg.send_message(chat, ask)
        if kind == "mvq":                         # the whole season, one by one
            mid, _, season = arg.partition(":")
            if not features.on("send_whole_season"):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="התכונה כבויה כרגע")
            ids = self.p.season_sources(int(mid), int(season or 0))[:40]
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"📥 שולח {len(ids)} פרקים…")
            for sid in ids:
                try:
                    await self.hub.movies.send(sid, uid)
                except Exception:  # noqa: BLE001 - one bad file does not stop the season
                    pass
                await asyncio.sleep(1.0)
            return
        if kind == "mvk":
            mid, _, mk = arg.partition(":")
            if mk not in MARKS:
                return
            cur = self.p.marks_of(uid, int(mid)).get(mk, False)
            try:
                self.p.mark(uid, int(mid), mk, not cur)
            except ValueError as e:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=str(e))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id,
                          text={"list": "נוסף לרשימה ❤️", "follow": "תקבל הודעה על פרקים חדשים 🔔"}.get(mk, "עודכן") if not cur else "הוסר")
            return
        if kind == "mvc":
            mid, _, what = arg.partition(":")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            bot = await self.hub.bot_username()
            link = f"https://t.me/{bot}?start=mv_{mid}" if bot else ""
            if what == "link":
                return await tg.send_message(chat, f"🔗 {link}" if link else "אין קישור כרגע")
            await self.send_card(chat, int(mid), bot, link)

    async def send_card(self, chat: int, mid: int, bot: str, link: str) -> None:
        from .share_card import make_card
        it = self.hub.movies.item(mid)
        if not it:
            return
        poster = None
        if it.get("poster"):
            try:
                r = await self.hub.router.client.get(it["poster"].replace("/w342/", "/w500/"), timeout=15)
                poster = r.content if r.status_code == 200 else None
            except Exception:  # noqa: BLE001 - no picture: a card without the poster
                poster = None
        jpg = await asyncio.to_thread(make_card, it["title"], it.get("year") or 0, it.get("rating") or 0,
                                      it.get("genres") or [], poster, bot)
        await self.hub.tg.send_photo_bytes(chat, jpg, caption=f"{it['title']}\n{link}"[:1000])

    # ------------------------------------------------------------ commands
    async def command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        send = self.bot._send
        if cmd == "/mylist" and features.on("my_list"):
            rows = self.p.marked(uid, "list", 30)
            if not rows:
                return await send(chat, "❤️ הרשימה שלך ריקה. במסך של כותר לוחצים \"🤍 לרשימה\".") or True
            kb = [[_b(f"{'📺' if r['type'] == 'series' else '🎬'} {r['title']}"[:60], f"mv:{r['id']}")] for r in rows]
            await send(chat, f"❤️ הרשימה שלי ({len(rows)})", reply_markup={"inline_keyboard": kb})
            return True
        if cmd == "/request" and features.on("movie_requests"):
            try:
                r = self.p.request(uid, rest)
            except ValueError as e:
                await send(chat, f"❌ {e}\nשימוש: /request שם הסרט")
                return True
            if r.get("exists"):
                await send(chat, f"✅ כבר יש: {r['title']}", reply_markup={"inline_keyboard": [[_b("פתיחה", f"mv:{r['movie_id']}")]]})
            else:
                await send(chat, "🙏 נרשם! תקבלו הודעה כשהוא ייכנס לקטלוג.")
            return True
        if cmd == "/sent" and features.on("send_history"):
            items = self.p.history(uid, 20)
            if not items:
                await send(chat, "📜 עוד לא נשלח לך כלום מהקטלוג.")
                return True
            from .. import wave3
            lines = [f"• {x['title']}" + (f" (ע{x['season']} פ{x['episode']})" if x["episode"] else "") + f" · {wave3.ago_he(x['ts'])}"
                     for x in items]
            await send(chat, "📜 מה קיבלתי\n" + "\n".join(lines))
            return True
        if cmd == "/kids" and features.on("kids_mode"):
            band = rest.strip() or "on"
            try:
                v = self.p.set_kids(uid, "" if band in ("off", "כבוי") else band)
            except ValueError as e:
                await send(chat, f"❌ {e}\nשימוש: /kids · /kids 5-8 · /kids off")
                return True
            await send(chat, "🧸 מצב ילדים פעיל" + (f" ({v})" if v and v != "on" else "") if v else "🧸 מצב ילדים כבוי")
            return True
        return False

    # ------------------------------------------------------------ inline: @bot שם סרט
    async def inline(self, q: dict) -> None:
        text = (q.get("query") or "").strip()
        rec = re.fullmatch(r"mv_(\d+)\s*(.*)", text, re.S) if features.on("friends_recs") else None
        if not features.on("inline_share") and not rec:
            return await self.hub.tg.call("answerInlineQuery", inline_query_id=q["id"], results=[], cache_time=60)
        uid = (q.get("from") or {}).get("id")
        if not self.hub.is_allowed(uid):
            return await self.hub.tg.call("answerInlineQuery", inline_query_id=q["id"], results=[], cache_time=60, is_personal=True)
        note = ""
        if rec:                                  # friends_recs: one title, with a personal line from the sender
            rows = self.hub.db.q("SELECT * FROM movies WHERE id=? AND hidden=0 AND rvis(id)", (int(rec.group(1)),))
            items = self.hub.movies.cards(rows)
            who = self.hub.community.display(uid) if getattr(self.hub, "community", None) else ""
            note = f"💌 {who} ממליץ/ה לך" + (f": {rec.group(2).strip()[:200]}" if rec.group(2).strip() else "") + "\n"
        else:
            items = self.hub.movies.search(text, 10) if text else self.hub.movies.browse(limit=10)["items"]
        bot = await self.hub.bot_username()
        res = []
        for c in items[:10]:
            link = f"https://t.me/{bot}?start=mv_{c['id']}" if bot else ""
            head = f"{'📺' if c['type'] == 'series' else '🎬'} {c['title']}" + (f" ({c['year']})" if c.get("year") else "")
            res.append({"type": "article", "id": str(c["id"]), "title": head,
                        "description": " · ".join(x for x in [", ".join(c.get("genres") or []), c.get("quality") or ""] if x),
                        **({"thumbnail_url": c["poster"]} if c.get("poster") else {}),
                        "input_message_content": {"message_text": f"{note}{head}\n{link}"},
                        **({"reply_markup": {"inline_keyboard": [[{"text": "🎬 לצפייה בבוט", "url": link}]]}} if link else {})})
        await self.hub.tg.call("answerInlineQuery", inline_query_id=q["id"], results=res, cache_time=120, is_personal=True)
