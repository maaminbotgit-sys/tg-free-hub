"""2.39.0: the bot's screens for section א (every genre, with pages) and section ט (the adult module).

mvg:<page>[:e]              the genres screen: every genre (TMDB's and ours), empty ones hidden (e = show them too),
                            "🔞 מבוגרים" last, alone in its row - for @yy15yy26 only.
mvgl:<genre>:<page>         the titles of a genre.
adl:...                     the adult module. EVERY adl: callback checks adult.visible() again before any work, and
                            answers "אין הרשאה" otherwise (also for someone who kept a callback_data from elsewhere).
                            (adl:, not ad:, because ad: is the whole admin panel; see DECISIONS.md.)
"""
from __future__ import annotations

import asyncio
import html
import logging

from . import features
from .movies import adult as A
from .movies import genres as G
from .telegram import TGError

log = logging.getLogger("adult.ui")

PER_ROW = 3
GENRES_PAGE = 24
TITLES_PAGE = 10
TIER_ROWS = [("core", "nude"), ("acts", "industry"), ("fetish", "relations")]
NO_RIGHT = "אין הרשאה"
BLOCKED = "הפקודה הזו חסומה."


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data[:64]}


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


class AdultUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.tg = hub.tg
        self.pending_vault: dict[int, dict] = {}

    @property
    def ad(self) -> A.Adult:
        return self.hub.adult

    # ================================================================== the genres screen (section א)
    def genre_list(self, uid: int, show_empty: bool = False) -> list[dict]:
        """Every genre for this viewer: ORDER first, then the rest by how many titles (section א.4), our categories,
        and empty ones only when asked. The adult genres are never in this list (they have their own button)."""
        counts = {g["id"]: g["count"] for g in self.hub.movies.genre_counts()}
        hidden = self.hub.restrict.hidden_genres(uid) | set(G.ADULT_IDS) | {G.ADULT_ID}
        known = [g for g in G.ORDER if G.name(g)]
        rest = [g for g in set(G.ALL_TMDB) | set(G.NAMES) | set(G.CUSTOM) | set(counts) if g not in known and G.name(g)]
        rest.sort(key=lambda g: (-counts.get(g, 0), G.name(g)))
        out = []
        for g in known + rest:
            if g in hidden or any(x["id"] == g for x in out):
                continue
            if not counts.get(g) and not show_empty:
                continue
            out.append({"id": g, "name": G.name(g), "count": counts.get(g, 0)})
        return out

    async def genres_screen(self, uid: int, chat: int, page: int = 0, show_empty: bool = False, frm: dict | None = None) -> None:
        items = self.genre_list(uid, show_empty)
        pages = max(1, (len(items) + GENRES_PAGE - 1) // GENRES_PAGE)
        page = max(0, min(page, pages - 1))
        part = items[page * GENRES_PAGE:(page + 1) * GENRES_PAGE]
        e = ":e" if show_empty else ""
        rows, row = [], []
        for g in part:
            row.append(_b(f"{g['name']} ({g['count']:,})" if g["count"] else g["name"], f"mvgl:{g['id']}:0"))
            if len(row) == PER_ROW:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if pages > 1:
            rows.append([_b("⬅️", f"mvg:{max(0, page - 1)}{e}"), _b(f"{page + 1}/{pages}", f"mvg:{page}{e}"),
                         _b("➡️", f"mvg:{min(pages - 1, page + 1)}{e}")])
        rows.append([_b("👁 להציג גם ריקים" if not show_empty else "🙈 להסתיר ריקים", f"mvg:0{'' if show_empty else ':e'}")])
        if features.on("adult_module") and A.visible(frm or {}) and page == pages - 1:   # the last thing, alone in its row
            rows.append([_b(G.ADULT_NAMES[G.ADULT_PARENT], "adl:h")])
        rows.append([_b("‹ חזרה לסרטים", "mvl:home")])
        text = f"🎭 ז'אנרים · {len(items)}" + (f" · עמוד {page + 1}/{pages}" if pages > 1 else "")
        await self.bot._send(chat, text, reply_markup={"inline_keyboard": rows})

    async def genre_titles(self, uid: int, chat: int, gid: int, page: int = 0) -> None:
        if gid in G.ADULT_IDS:
            return await self.genres_screen(uid, chat, 0)
        res = self.hub.movies.browse(genre=gid, offset=page * TITLES_PAGE, limit=TITLES_PAGE, total=True)
        items = res["items"]
        rows = []
        for f in items:
            icon = "📺" if f["type"] == "series" else "🎬"
            rows.append([_b(f"{icon} {f['title'][:40]}" + (f" · {f['year']}" if f.get("year") else ""), f"mv:{f['id']}")])
        total = res.get("total", len(items))
        pages = max(1, (total + TITLES_PAGE - 1) // TITLES_PAGE)
        rows.append([_b("⬅️", f"mvgl:{gid}:{max(0, page - 1)}"), _b(f"{page + 1}/{pages}", f"mvgl:{gid}:{page}"),
                     _b("➡️", f"mvgl:{gid}:{min(pages - 1, page + 1)}")])
        rows.append([_b("‹ חזרה לז'אנרים", "mvg:0")])
        await self.bot._send(chat, f"🎭 {G.name(gid)} · {total:,} כותרים" if items else f"🎭 {G.name(gid)}: אין כותרים עדיין.",
                             reply_markup={"inline_keyboard": rows})

    async def genres_callback(self, cb: dict) -> None:
        uid, data = cb["from"]["id"], cb.get("data", "")
        chat = (cb.get("message") or {}).get("chat", {}).get("id", uid)
        await self._answer(cb["id"])
        p = data.split(":")
        if p[0] == "mvg":
            page = int(p[1]) if len(p) > 1 and p[1].isdigit() else 0
            return await self.genres_screen(uid, chat, page, show_empty=len(p) > 2 and p[2] == "e", frm=cb.get("from"))
        if p[0] == "mvgl" and len(p) > 2:
            return await self.genre_titles(uid, chat, int(p[1]), int(p[2]) if p[2].isdigit() else 0)

    # ================================================================== the adult module (section ט.5)
    async def command(self, uid: int, chat: int, frm: dict) -> None:
        """/adult: the module for @yy15yy26; anyone else: "הפקודה הזו חסומה."."""
        if not A.visible(frm) or not features.on("adult_module"):
            return await self.bot._send(chat, BLOCKED)
        await self.home(chat, None)

    def _home_markup(self) -> dict:
        empty = self.ad.empty_tiers()
        rows = []
        for a, b in TIER_ROWS:
            rows.append([_b(("⚠️ " if t in empty else "") + G.ADULT_NAMES[A.TIER_ID[t]], f"adl:r:{t}:0:0") for t in (a, b)])
        rows.append([_b("🎬 הכול", "adl:r:all:0:0")])
        rows.append([_b("‹ חזרה לז'אנרים", "mvg:0")])
        return {"inline_keyboard": rows}

    def _home_text(self) -> str:
        n = self.ad.count(None)
        return (f"<b>{esc(G.ADULT_NAMES[G.ADULT_PARENT])}</b>\nתוכן למבוגרים בלבד, לפי תגיות TMDB, דירוגי גיל וסימון 18+"
                + (f" · {n:,} כותרים" if n else "") + ".")

    async def home(self, chat: int, msg: dict | None) -> None:
        if msg and msg.get("photo"):                   # from a result (a picture): the categories as a new screen
            try:
                await self.tg.call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
            except TGError:
                pass
            msg = None
        if msg and msg.get("message_id"):
            try:
                await self.tg.call("editMessageText", chat_id=chat, message_id=msg["message_id"], text=self._home_text(),
                                   parse_mode="HTML", reply_markup=self._home_markup())
                return
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return
        await self.tg.send_message(chat, self._home_text(), parse_mode="HTML", reply_markup=self._home_markup())

    def _result(self, tier: str, page: int, idx: int) -> tuple[dict, dict | None]:
        res = self.ad.page(None if tier == "all" else tier, page, per=20)
        it = res["items"][idx] if 0 <= idx < len(res["items"]) else None
        return res, it

    def _caption(self, tier: str, res: dict, it: dict, idx: int) -> str:
        label = G.ADULT_NAMES[A.TIER_ID[res["tier"]]] if res.get("tier") else "הכול"
        warn = "⚠️ הקטגוריה ריקה כרגע, מוצגת קטגוריית האב\n" if res.get("fallback") else ""
        head = f"{warn}🔞 {esc(label)} · עמוד {res['page'] + 1}/{res['pages']} · {idx + 1}/{len(res['items'])}"
        line = f"<b>{esc(it['title'] or it['orig_title'])}</b>" + (f" ({it['year']})" if it["year"] else "")
        if it["rating"]:
            line += f" · ⭐ {it['rating']:.1f}"
        ov = (it.get("overview") or "").strip()
        if len(ov) > 280:
            ov = ov[:278].rsplit(" ", 1)[0] + "…"
        listing = "\n".join(("▶️ " if i == idx else f"{i + 1}. ") + esc((x["title"] or x["orig_title"])[:34])
                            for i, x in enumerate(res["items"]))
        text = "\n".join(x for x in (head, "", line, esc(ov), "", listing) if x is not None)
        return text[:1020]

    def _result_markup(self, tier: str, res: dict, idx: int) -> dict:
        page, n, pages = res["page"], len(res["items"]), res["pages"]
        prev = f"adl:r:{tier}:{page}:{idx - 1}" if idx > 0 else (f"adl:r:{tier}:{page - 1}:19" if page > 0 else "adl:e:first")
        nxt = f"adl:r:{tier}:{page}:{idx + 1}" if idx < n - 1 else (f"adl:r:{tier}:{page + 1}:0" if page < pages - 1 else "adl:e:last")
        return {"inline_keyboard": [[_b("⬅️", prev), _b("🔄", f"adl:f:{tier}:{page}:{idx}"), _b("➡️", nxt)],
                                    [_b("ℹ️ פרטים", f"adl:i:{tier}:{page}:{idx}")],
                                    [_b("‹ קטגוריות", "adl:h")]]}

    async def results(self, chat: int, msg: dict | None, tier: str, page: int, idx: int) -> None:
        from .movies.tmdb import img
        from .vp_format import card_bytes
        res, it = self._result(tier, page, idx)
        if it is None:
            if idx > 0 and res["items"]:                          # (a list that got shorter): the last one
                return await self.results(chat, msg, tier, page, len(res["items"]) - 1)
            return await self._empty(chat, msg)
        cap = self._caption(tier, res, it, idx)
        kb = self._result_markup(tier, res, idx)
        url = img(it["poster"], "w500") if it.get("poster") else (img(it["backdrop"], "w780") if it.get("backdrop") else "")
        editing = bool(msg and msg.get("photo"))
        try:
            if url:
                if editing:
                    await self.tg.call("editMessageMedia", chat_id=chat, message_id=msg["message_id"],
                                       media={"type": "photo", "media": url, "caption": cap, "parse_mode": "HTML"}, reply_markup=kb)
                else:
                    await self.tg.call("sendPhoto", chat_id=chat, photo=url, caption=cap, parse_mode="HTML", reply_markup=kb)
                    await self._drop(chat, msg)
                return
        except TGError as e:                                     # a picture Telegram could not fetch: the gradient card
            if "not modified" in (e.description or ""):
                return
            log.info("adult poster: %s", e)
        data = await asyncio.to_thread(card_bytes, it["title"] or it["orig_title"] or "")
        if editing:
            await self.tg.call_files("editMessageMedia", {"card": ("card.jpg", data)}, chat_id=chat, message_id=msg["message_id"],
                                     media={"type": "photo", "media": "attach://card", "caption": cap, "parse_mode": "HTML"},
                                     reply_markup=kb)
        else:
            await self.tg.call_files("sendPhoto", {"photo": ("card.jpg", data)}, chat_id=chat, caption=cap, parse_mode="HTML",
                                     reply_markup=kb)
            await self._drop(chat, msg)

    async def _drop(self, chat: int, msg: dict | None) -> None:
        if msg and msg.get("message_id") and not msg.get("photo"):
            try:
                await self.tg.call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
            except TGError:
                pass

    async def _empty(self, chat: int, msg: dict | None) -> None:
        kb = {"inline_keyboard": [[_b("‹ קטגוריות", "adl:h")]]}
        if msg and msg.get("photo"):
            await self._drop_photo(chat, msg)
            msg = None
        if msg and msg.get("message_id"):
            try:
                await self.tg.call("editMessageText", chat_id=chat, message_id=msg["message_id"], text="אין תוצאות בעמוד הזה",
                                   reply_markup=kb)
                return
            except TGError:
                pass
        await self.tg.send_message(chat, "אין תוצאות בעמוד הזה", reply_markup=kb)

    async def _drop_photo(self, chat: int, msg: dict) -> None:
        try:
            await self.tg.call("deleteMessage", chat_id=chat, message_id=msg["message_id"])
        except TGError:
            pass

    async def details(self, chat: int, tier: str, page: int, idx: int) -> None:
        res, it = self._result(tier, page, idx)
        if it is None:
            return await self._empty(chat, None)
        tiers = ", ".join(G.ADULT_NAMES[A.TIER_ID[t]] for t in A._split(it["tiers"])) or G.ADULT_NAMES[G.ADULT_PARENT]
        lines = [f"<b>{esc(it['title'] or it['orig_title'])}</b>" + (f" ({it['year']})" if it["year"] else "")]
        if it["orig_title"] and it["orig_title"] != it["title"]:
            lines.append(esc(it["orig_title"]))
        lines.append(f"⭐ {it['rating']:.1f}" if it["rating"] else "")
        lines.append("🏷 " + esc(tiers))
        if it.get("overview"):
            lines += ["", esc(it["overview"])]
        rows = []
        if it.get("movie_id"):
            lines.append("\n📦 הכותר נמצא בקטלוג")
            rows.append([_b("🎬 לקבצים", f"mv:{it['movie_id']}")])
        rows.append([_b("‹ חזרה", f"adl:r:{tier}:{page}:{idx}")])
        await self.tg.send_message(chat, "\n".join(x for x in lines if x is not None)[:4000], parse_mode="HTML",
                                   reply_markup={"inline_keyboard": rows})

    async def callback(self, cb: dict) -> None:
        """Every adl: button: the gate first, then the work."""
        cb_id = cb.get("id")
        if not A.visible(cb) or not features.on("adult_module"):
            await self._answer(cb_id, NO_RIGHT, alert=True)
            return
        uid = cb["from"]["id"]
        data = cb.get("data", "")
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}).get("id", uid)
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        if act == "e":
            return await self._answer(cb_id, "זה הכותר הראשון" if p[-1] == "first" else "זה הכותר האחרון ברשימה")
        if act in ("r", "f") and len(p) >= 5:
            tier = p[2] if p[2] in A.TIERS else "all"
            page, idx = max(0, int(p[3]) if p[3].lstrip("-").isdigit() else 0), int(p[4]) if p[4].lstrip("-").isdigit() else 0
            await self._answer(cb_id, "🔄 מרענן…" if act == "f" else None)
            return await self.results(chat, msg if msg.get("photo") or msg.get("message_id") else None, tier, page, max(0, idx))
        if act == "i" and len(p) >= 5:
            await self._answer(cb_id)
            return await self.details(chat, p[2] if p[2] in A.TIERS else "all", int(p[3]), int(p[4]))
        if act == "h":
            await self._answer(cb_id)
            return await self.home(chat, msg)
        if act == "refresh":
            await self._answer(cb_id, "🔄 מרענן את התגיות והכותרים ברקע…")
            return self._refresh_bg(chat)
        if act == "vault":
            await self._answer(cb_id)
            return await self.vault_screen(chat)
        if act == "kw" and len(p) > 2 and p[2].isdigit():                     # 2.40.0: a missing tag
            await self._answer(cb_id)
            return await self.keyword_choice(chat, int(p[2]))
        if act == "kp" and len(p) > 3 and p[2].isdigit() and p[3].isdigit():
            name = self.ad.pick_keyword(int(p[2]), int(p[3]))
            await self._answer(cb_id, f"✅ «{name}» נוספה" if name else "התגית כבר טופלה")
            return await self.vault_screen(chat)
        if act == "ks" and len(p) > 2 and p[2].isdigit():
            name = self.ad.skip_keyword(int(p[2]))
            await self._answer(cb_id, f"⏭ דילגתי על «{name}»" if name else "התגית כבר טופלה")
            return await self.vault_screen(chat)
        if act == "vdel":
            self.ad.clear_vault()
            await self._answer(cb_id, "המחסן בוטל")
            return await self.vault_screen(chat)
        if act in ("vy", "vn", "vc", "vx") and len(p) > 2:
            return await self.vault_answer(cb, act, int(p[2]))
        await self._answer(cb_id)

    async def _answer(self, cb_id, text: str | None = None, alert: bool = False) -> None:
        if not cb_id:
            return
        try:
            await self.tg.call("answerCallbackQuery", callback_query_id=cb_id, **({"text": text} if text else {}),
                               **({"show_alert": True} if alert else {}))
        except TGError:
            pass

    def _refresh_bg(self, chat: int) -> None:
        async def go():
            try:
                r = await self.ad.refresh_all(force_keywords=True)
            except Exception as e:  # noqa: BLE001
                return await self.tg.send_message(chat, f"⚠️ הרענון נכשל: {str(e)[:200]}")
            if r.get("skipped"):
                return await self.tg.send_message(chat, f"⚠️ {r.get('reason') or 'אין חיבור ל-TMDB'}")
            kw = r.get("keywords") or {}
            await self.tg.send_message(chat, f"🔞 עודכן: {r['titles']:,} כותרים · תגיות חדשות {kw.get('resolved', 0)}, "
                                             f"בלי התאמה מדויקת {kw.get('missed', 0)} · דירוג {r.get('cert')} · "
                                             f"{r.get('catalog', 0):,} כותרים בקטלוג")
        asyncio.get_running_loop().create_task(go())

    # ================================================================== the vault (section ט.6)
    async def ask_vault(self, frm_ctx, cid: int, title: str, chat_type: str) -> bool:
        """After the questions that exist already: "📼 האם זה המחסן שלי?" - shown ONLY to @yy15yy26."""
        if not features.on("adult_module") or not A.visible(frm_ctx):
            return False
        who = (frm_ctx.get("from") or {}).get("id") if isinstance(frm_ctx, dict) else None
        if not who:
            return False
        self.pending_vault[cid] = {"title": title, "type": chat_type}
        await self.tg.send_message(who, f"📼 האם «{esc(title)}» הוא המחסן שלי? תוכן מבוגרים יישלח לכאן",
                                   reply_markup={"inline_keyboard": [[_b("✅ כן, זה המחסן שלי", f"adl:vy:{cid}"),
                                                                       _b("❌ לא", f"adl:vn:{cid}")]]})
        return True

    async def _bot_member(self, cid: int) -> dict:
        me = await self.tg.call("getMe")
        return await self.tg.call("getChatMember", chat_id=cid, user_id=me["id"]) or {}

    async def vault_answer(self, cb: dict, act: str, cid: int) -> None:
        cb_id = cb.get("id")
        chat = ((cb.get("message") or {}).get("chat") or {}).get("id") or cb["from"]["id"]
        if act == "vn":
            self.pending_vault.pop(cid, None)
            return await self._answer(cb_id, "בסדר, לא שיניתי כלום.")
        await self._answer(cb_id)
        info = self.pending_vault.get(cid) or {}
        try:
            ch = await self.tg.call("getChat", chat_id=cid) or {}
        except TGError:
            ch = {}
        ctype = ch.get("type") or info.get("type") or "supergroup"
        title = ch.get("title") or info.get("title") or "המחסן"
        prev = self.ad.vault()
        if act == "vy" and prev and prev["chat_id"] != cid:          # one vault: replacing asks first
            kind = "ערוץ" if prev["chat_type"] == "channel" else "קבוצה"
            return await self.tg.send_message(chat, f"כבר יש מחסן: {kind} «{esc(prev['title'])}». להחליף אותו ב«{esc(title)}»?",
                                              reply_markup={"inline_keyboard": [[_b("✅ להחליף", f"adl:vx:{cid}"),
                                                                                  _b("❌ להשאיר", f"adl:vn:{cid}")]]})
        if ctype == "channel":
            try:
                m = await self._bot_member(cid)
            except TGError:
                m = {}
            if m.get("status") != "administrator" or not m.get("can_post_messages", False):
                return await self.tg.send_message(chat, "תן לבוט הרשאת \"פרסום הודעות\" בערוץ ונסה שוב.",
                                                  reply_markup={"inline_keyboard": [[_b("🔄 בדוק שוב", f"adl:vc:{cid}")]]})
            self.ad.set_vault(cid, "channel", title, {})
            await self._welcome(cid, None)
            return await self._summary(chat, cid, title, "channel")
        if not ch.get("is_forum"):
            return await self.tg.send_message(chat, "הפעל נושאים בהגדרות הקבוצה (Topics), ואז לחץ על 🔄 בדוק שוב.",
                                              reply_markup={"inline_keyboard": [[_b("🔄 בדוק שוב", f"adl:vc:{cid}")]]})
        try:
            m = await self._bot_member(cid)
        except TGError:
            m = {}
        if not m.get("can_manage_topics"):
            return await self.tg.send_message(chat, "תן לבוט הרשאת ניהול נושאים (Manage Topics), ואז לחץ על 🔄 בדוק שוב.",
                                              reply_markup={"inline_keyboard": [[_b("🔄 בדוק שוב", f"adl:vc:{cid}")]]})
        topics: dict = {}
        names = [("general", f"{G.ADULT_NAMES[G.ADULT_PARENT]} · כללי")] + [(t, f"🔞 {G.ADULT_NAMES[A.TIER_ID[t]]}") for t in A.TIERS]
        for key, name in names:
            try:
                r = await self.tg.call("createForumTopic", chat_id=cid, name=name)
                topics[key] = int(r["message_thread_id"])
            except (TGError, KeyError, TypeError) as e:
                log.info("adult topic %s: %s", key, e)
        if len(topics) < len(names):
            return await self.tg.send_message(chat, f"נוצרו רק {len(topics)} מתוך {len(names)} נושאים. בדוק את ההרשאות ונסה שוב.",
                                              reply_markup={"inline_keyboard": [[_b("🔄 בדוק שוב", f"adl:vc:{cid}")]]})
        self.ad.set_vault(cid, "supergroup", title, topics)
        for key, tid in topics.items():
            await self._welcome(cid, tid, key)
        await self._summary(chat, cid, title, "group")

    async def _welcome(self, cid: int, thread: int | None, key: str = "") -> None:
        label = G.ADULT_NAMES[A.TIER_ID[key]] if key in A.TIER_ID else "כללי"
        p = {"message_thread_id": thread} if thread else {}
        try:
            m = await self.tg.call("sendMessage", chat_id=cid, text=f"📼 {G.ADULT_NAMES[G.ADULT_PARENT]} · {label}\n"
                                                                     "הכותרים נשלחים לכאן לבד, מסודרים.", disable_notification=True, **p)
            await self.tg.call("pinChatMessage", chat_id=cid, message_id=int(m["message_id"]), disable_notification=True)
        except (TGError, KeyError, TypeError) as e:
            log.info("adult welcome: %s", e)

    async def _summary(self, chat: int, cid: int, title: str, kind: str) -> None:
        from .vault_posts import link
        n = len(self.ad.adult_ids())
        queued = self.hub.vault_posts.fill_adult() if hasattr(self.hub.vault_posts, "fill_adult") else 0
        where = "7 נושאים" if kind == "group" else "זרם אחד עם כותרת לכל קטגוריה"
        await self.tg.send_message(chat, f"📼 «{esc(title)}» הוא המחסן שלך ({where}).\n{n:,} כותרים מבוגרים בקטלוג · {queued:,} בתור לשליחה.\n"
                                         f"{link(cid, 0, 1)}", disable_web_page_preview=True)

    async def vault_screen(self, chat: int) -> None:
        v = self.ad.vault()
        rows = []
        if v:
            kind = "ערוץ (זרם)" if v["chat_type"] == "channel" else f"קבוצת פורום ({len(v['topics'])} נושאים)"
            text = f"📼 המחסן שלי: «{esc(v['title'])}»\n{kind} · מאז {v['created_at']}\n\nכדי להחליף: הוסף את הבוט כמנהל ליעד החדש ואשר את השאלה."
            rows.append([_b("🗑 ביטול המחסן", "adl:vdel")])
        else:
            text = "📼 עוד אין מחסן. הוסף את הבוט כמנהל לקבוצת פורום או לערוץ, ותופיע השאלה \"האם זה המחסן שלי?\"."
            text += ("\n\nאיך עושים את זה: פותחים קבוצה חדשה, מפעילים בה נושאים (Topics) בהגדרות הקבוצה, מוסיפים את "
                     "הבוט כמנהל עם הרשאה לנהל נושאים ולמחוק הודעות, ולוחצים \"כן\" בשאלה שתגיע. אפשר גם ערוץ: מוסיפים "
                     "את הבוט כמנהל שמפרסם הודעות.")
        rows.append([_b("🔄 רענן תגיות מבוגרים", "adl:refresh")])
        misses = self.ad.misses()
        if misses:
            text += (f"\n\nℹ️ {len(misses)} תגיות לא נמצאו ב-TMDB בשם הזה. זה לא באג: בלי התגית, הכותרים שלה פשוט לא נאספים "
                     "דרכה. אפשר ללחוץ על תגית ולבחור את השם הנכון מתוך 5 הקרובים, או לדלג עליה.")
            if features.on("adult_tags_tolerant"):
                btns = [_b(f"🏷 {m['name'][:24]}", f"adl:kw:{m['rid']}") for m in misses[:16]]
                rows += [btns[i:i + 2] for i in range(0, len(btns), 2)]
            else:
                text += "\n" + ", ".join(m["name"] for m in misses[:20])
        await self.tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})

    async def keyword_choice(self, chat: int, rid: int, edit: int | None = None) -> None:
        """2.40.0: one missing tag: the 5 closest TMDB names to choose from, or skip."""
        row = next((m for m in self.ad.misses() if int(m["rid"]) == int(rid)), None)
        if row is None:
            await self.tg.send_message(chat, "התגית הזו כבר טופלה.")
            return
        cands = self.ad.candidates(row["name"])
        text = f"🏷 «{esc(row['name'])}» לא נמצאה ב-TMDB בדיוק בשם הזה."
        rows = [[_b(c["name"][:40], f"adl:kp:{rid}:{c['id']}")] for c in cands]
        text += "\nבחרו את השם הנכון:" if cands else "\nאין ב-TMDB שמות קרובים."
        rows.append([_b("⏭ לדלג על התגית", f"adl:ks:{rid}")])
        await self.tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})
