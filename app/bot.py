import asyncio
import logging
import os
import re
import tempfile
import time
import urllib.parse

from . import applogin, conversations
from . import cards as cardlib
from . import files as filelib
from .admin_ui import AdminUI
from .apk import ApkError
from .apk.tg_ui import ApkUI
from .phone.agent import PhoneError, render_audit
from .phone.tg_ui import PhoneTgUI
from .ai.smart import MODE_HE, MODES
from .ai.presets import PRESETS, key_problem
from .ai.router import AllProvidersFailed, explain
from .ai_x import AILimit
from .hub import Hub, RateLimited
from .jobs import JobError
from .media.common import MediaError
from .movies import MovieError
from .telegram import TGError
from .tguser.history import HistoryError
from . import features
from .registry import surfaces as regsf
from . import wave3
from .credits import credits_text
from .version import APP_VERSION
from .tguser import store as tgstore
from .remote import Remote
from .tguser.manager import TgUserError
from .coderepo_ui import CodeRepoUI
from .dl_ui import DownloadUI, parse_args as parse_dl_args
from .home_ui import NEW_LABELS, HomeUI
from .stores_ui import StoresUI
from .music import MusicError
from .music.tg_ui import MusicUI
from .syscheck import SelfTestUI
from .update_ui import UpdateUI
from .updater import UpdateError

log = logging.getLogger("bot")

BTN_SEARCH, BTN_AI, BTN_VIDEO, BTN_DL = "🔎 חיפוש קבצים", "🤖 שאל את ה-AI", "🎬 יצירת סרטון", "⬇️ הורדה מקישור"
BTN_JOBS, BTN_HIST, BTN_MENU, BTN_ADMIN, BTN_HELP = "📋 המשימות שלי", "💬 ההיסטוריה שלי", "📂 תפריט", "⚙️ ניהול", "❓ עזרה"
BTN_PHONE, BTN_STOP = "📱 שליטה בטלפון", "🛑 עצירת חירום"
BTN_MOVIES, BTN_MODEL, BTN_APK, BTN_MUSIC = "🎬 הסרטים", "🧠 בחירת מודל", "📱 בניית APK", "🎵 מוזיקה"
LABELS = {BTN_SEARCH: "search", BTN_AI: "ai", BTN_VIDEO: "video", BTN_DL: "download", BTN_JOBS: "jobs",
          BTN_HIST: "history", BTN_MENU: "menu", BTN_ADMIN: "admin", BTN_HELP: "help",
          BTN_PHONE: "phone", BTN_STOP: "stop", BTN_MOVIES: "movies", BTN_MODEL: "model", BTN_APK: "apk",
          BTN_MUSIC: "music", **NEW_LABELS}
OLD_LABELS = set(LABELS) - set(NEW_LABELS)
USER_ERRORS = (JobError, MediaError, TgUserError, PhoneError, MovieError, HistoryError, ApkError, UpdateError, MusicError)
TIER_ICON = {"fast": "⚡", "balanced": "⚖️", "strong": "🧠"}
TIER_WORDS = {"fast": "fast", "מהיר": "fast", "balanced": "balanced", "מאוזן": "balanced", "strong": "strong", "חזק": "strong"}
SECRET_COMMANDS = ("/addkey", "/addlitellm", "/setsession", "/setapi", "/settmdb", "/github", "/coderepo")   # their messages contain secrets: deleted right away

HELP = (
    "👋 ברוך הבא!\n\n"
    "• כתוב לי כל שאלה ואענה (עוזר AI)\n"
    "• /movies - כל הסרטים והסדרות (או /movies שם לחיפוש)\n"
    "• /music - נגן המוזיקה: חיפוש, מצעדים, ייבוא פלייליסט מדיזר או מספוטיפיי\n"
    "• /model - בחירת המודל שעונה לך (Gemini, Claude, GPT...)\n"
    "• /search מילות חיפוש - חיפוש קבצים וסרטונים\n"
    "• /video נושא - יצירת סרטון קצר עם AI (אפשר -l en לשפה, -n 6 למספר סצנות)\n"
    "• /dl קישור - הורדת קובץ או סרטון מקישור | /dl קישור mp3 לשמע בלבד | /dl קישור 1080 לאיכות\n"
    "• /dlprefs - ברירת המחדל להורדות: איכות וידאו, פורמט ואיכות שמע\n"
    "• /clip קישור התחלה סוף - חיתוך קטע, למשל /clip URL 1:30 2:10 (מנהלים)\n"
    "• /jobs - המשימות שלי | /cancel מספר - ביטול משימה\n"
    "• /reset - ניקוי ההקשר של השיחה\n"
    "• או פתח את האפליקציה בכפתור למטה"
)
APK_HELP = (
    "\n\n📱 מפעל APK (אפליקציות אנדרואיד בחשבון ה-GitHub שלך):\n"
    "/github טוקן - חיבור GitHub (ההודעה נמחקת) | /github off - ניתוק\n"
    "/apk - מסך ראשי | /apk new - אפליקציה חדשה (מאתר, zip או תיאור) | /apk list - האפליקציות שלי\n"
    "שדרג את שם-האפליקציה: מה לשנות - שדרוג לפי תיאור, ישר מהצ'אט"
)
ADMIN_HELP = (
    "\n\n🔧 פקודות מנהל:\n"
    "/providers - רשימת ספקים ומפתחות\n"
    "/addkey ספק מפתח [שם] - הוספת מפתח (ספק = gemini, groq, openrouter... או שם ספק קיים)\n"
    "/addprovider שם סוג כתובת מודל - ספק חדש (סוג: openai / gemini / anthropic)\n"
    "/setmodel ספק מודל - החלפת מודל ברירת המחדל של ספק\n"
    "/automodel on|off - מעבר אוטומטי לגרסאות חדשות של המודלים | /refreshmodels - בדיקה עכשיו\n"
    "/testai [ספק] - בדיקת חיבור\n"
    "\n🎬 סרטים:\n"
    "/catalog - עדכון הקטלוג (קריאת קבצים מהקבוצות, פוסטרים וז'אנרים) | /catalog full - בנייה מחדש\n"
    "/settmdb מפתח - פוסטרים, תקצירים וז'אנרים בעברית מ-TMDB (חינם)\n"
    "/backup - שליחת גיבוי למסד\n"
    "\n🛠 ניהול מתוך הצ'אט (בלי גישה לשרת):\n"
    "/login - חיבור חשבון הטלגרם שלך (טלפון + קוד בלוח מספרים) | /logout - ניתוק\n"
    "/setapi api_id api_hash - הגדרת מפתחות טלגרם\n"
    "/settings - הגדרות עם כפתורים | /set שם ערך - שינוי הגדרה\n"
    "/users | /allow מזהה | /disallow מזהה - מי מורשה להשתמש בבוט\n"
    "/autosync add|remove קבוצה - קבוצות שנסרקות בכל הפעלה\n"
    "/logs [שורות] - לוג אחרון | /diag - קובץ אבחון (בלי סודות)\n"
    "/restart - הפעלה מחדש | /update - עדכון גרסה (שולחים לבוט את קובץ ה-zip)\n"
    "/coderepo - הקוד של הבוט נשמר ב-GitHub אחרי כל עדכון (/coderepo טוקן לחיבור)\n"
    "/selftest - בדיקה אמיתית: עדכון מתוך הבוט, מפעל ה-APK וגיבוי הקוד\n"
    "/musicstore - הגדרת ערוץ המחסן של השירים\n"
    "\n🧬 שדרוג עצמי:\n"
    "/upgrade מה להוסיף - ה-AI כותב תוסף, בודק אותו ושואל אותך מה לעשות\n"
    "/addcode שם + קוד (או קובץ .py עם הכיתוב /addcode שם) - בדיקת קוד שלך\n"
    "/versions - הגרסאות | /rollback [0.3] - חזרה לגרסה | /version - מה פעיל\n"
    "/check - חיפוש באגים בכל הקוד | /menu - תפריט כפתורים\n"
    "כדי לשחזר: שלח את קובץ הגיבוי עם הכיתוב /restore\n"
    "קבצים שתשלח לכאן או לערוץ שהבוט מנהל נוספים אוטומטית לאינדקס."
)


def _kb_results(found: list[dict]) -> dict:
    rows = []
    for f in found[:10]:
        icon = {"video": "🎬", "audio": "🎵"}.get(f["kind"], "📄")
        rows.append([{"text": f"{icon} {f['name'][:45]} · {f['size_h']}", "callback_data": f"send:{f['id']}"}])
    return {"inline_keyboard": rows}


def _kb_movies(found: list[dict]) -> dict:
    rows = []
    for f in found[:10]:
        icon = "📺" if f["type"] == "series" else "🎬"
        extra = " · ".join(x for x in (str(f["year"]) if f["year"] else "", f["quality"]) if x)
        rows.append([{"text": f"{icon} {f['title'][:40]}" + (f" · {extra}" if extra else ""), "callback_data": f"mv:{f['id']}"}])
    return {"inline_keyboard": rows}


class Bot:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.tg = hub.tg
        self.s = hub.s
        self.admin = AdminUI(hub, self)
        self.phone_ui = PhoneTgUI(hub, self)
        self.apk_ui = ApkUI(hub, self)
        self.update_ui = UpdateUI(hub, self)
        self.coderepo_ui = CodeRepoUI(hub, self)
        self.music_ui = MusicUI(hub, self)
        self.dl_ui = DownloadUI(hub, self)
        self.selftest_ui = SelfTestUI(hub, self)
        self.home = HomeUI(hub, self)
        from .my_ui import MyUI
        self.my_ui = MyUI(hub, self)
        from .movies.bot_extra import MoviesBotExtra
        self.mv_extra = MoviesBotExtra(self)
        from .community_bot import CommunityBot
        self.cmb = CommunityBot(self)                     # wave 6 A
        from .account_bot import AccountBot, register_entries as _acc_entries
        self.acb = AccountBot(self)                       # wave 6 D
        _acc_entries()
        from .admin_more_bot import AdminMoreBot, register_entries as _am_entries
        self.amb = AdminMoreBot(self)                     # wave 7 C
        _am_entries()
        from .ai_x_bot import AIXBot, register_entries as _ax_entries
        self.axb = AIXBot(self)                           # wave 8 A
        _ax_entries()
        from .adv_bot import AdvBot, register_entries as _av_entries
        self.avb = AdvBot(self)                           # wave 9
        _av_entries()
        self.stores = StoresUI(hub, self)
        from .linkflow import LinkFlow
        self.links = LinkFlow(hub, self)                  # 2.31.0: links sent without a command
        from .keypaste import KeyPaste
        self.keypaste = KeyPaste(self)                    # 2.36.0: an AI key pasted alone (Groq, Cloudflare + Account ID...)
        from .restrict_ui import RestrictUI
        self.rui = RestrictUI(hub, self)                  # 2.31.0: visible genres, 18+ (the owner)
        from .adult_ui import AdultUI
        self.adult_ui = AdultUI(hub, self)
        hub.bot_ref = self                                # (the hub's modules reach the bot's screens through this)                # 2.39.0: every genre with pages (a), the adult module (ט)
        from .review_ui import ReviewUI
        self.review = ReviewUI(hub, self)                 # 2.32.0: the review queue, 🛡 filter rules
        from .groups_v232 import GroupsUI
        self.gx2 = GroupsUI(hub, self)                    # 2.32.0: full scans, joining and leaving, search everywhere
        self.pending: dict[int, str] = {}      # what the next plain message means (search / video / download)
        self.remote = Remote(hub, self)
        self._entry = None

    async def handle(self, update: dict) -> None:
        perf = getattr(self.hub, "perf", None)
        if perf is not None and perf.duplicate(update.get("update_id")):      # webhook_dedupe (wave 8)
            return
        cb = update.get("callback_query") or {}
        msg = update.get("message") or cb.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        cardlib.begin(chat, msg.get("message_id") if cb else None)
        self._entry = None                                         # wave 9: the button / command being handled (self heal)
        self._entry_uid = None
        _t0 = time.perf_counter()
        frm = (update.get("message") or {}).get("from") or cb.get("from") or (update.get("inline_query") or {}).get("from") or {}
        rs = getattr(self.hub, "restrict", None)
        if rs is not None:                                         # 2.31.0: whose view of the catalog (server side)
            from .restrict import set_viewer
            set_viewer(frm.get("id"))
            rs.see_user(frm)
        ad = getattr(self.hub, "adult", None)
        if ad is not None and frm:                                 # 2.39.0: the id of @yy15yy26, for id-only places
            ad.see({"from": frm})
        fast = getattr(self.hub, "fast", None)                     # 2.31.0 fast_replies
        _ack = fast.begin_callback(cb.get("id"), chat) if fast is not None and cb else None
        _typing = None
        if fast is not None and not cb and (update.get("message") or {}).get("chat", {}).get("type") == "private":
            _typing = fast.typing_later(chat)
        am = getattr(self.hub, "advm", None)
        if am is not None:
            am.seen("bot", ((update.get("message") or {}).get("from") or cb.get("from") or {}).get("id"))
        try:
            if "callback_query" in update:
                await self.on_callback(update["callback_query"])
            elif "inline_query" in update:                # @bot name of a movie (inline_share)
                await self.mv_extra.inline(update["inline_query"])
            elif "channel_post" in update:
                post = update["channel_post"]
                cid = (post.get("chat") or {}).get("id")
                if self.hub.music.is_store(cid):          # songs the admin put in the song storage join the library
                    await self.hub.music.on_store_post(post)
                elif self.hub.movies.is_store(cid):       # videos in the movie storage join the catalog
                    await self.hub.movies.on_store_post(post)
                else:
                    filelib.index_message(self.hub.db, post)
            elif "my_chat_member" in update:              # added to / removed from a channel (storage channels)
                mcm = update["my_chat_member"]
                bj = getattr(self.hub, "botjoin", None)
                if bj is not None:                                          # 2.45.0: added by hand to a source group / channel
                    try:
                        bj.on_my_chat_member(mcm)
                    except Exception as e:  # noqa: BLE001
                        log.info("bot join: %s", e)
                if await self.hub.vault_posts.on_my_chat_member(mcm):       # 2.34.0: the owner's group / a genre group
                    pass
                elif not await self.hub.vault.on_my_chat_member(mcm):       # 2.31.0: the storage group
                    await self.stores.on_my_chat_member(mcm)
            elif "message" in update:
                await self.on_message(update["message"])
            elif "poll_answer" in update:                 # polls: a vote in a poll the admin sent
                self.hub.community.poll_answer(update["poll_answer"])
        except TGError as e:
            log.warning("telegram error: %s", e)
        except USER_ERRORS as e:            # a refusal the user should read (limits, missing setup), never a "bug"
            if chat:
                uid = ((update.get("message") or {}).get("from") or cb.get("from") or {}).get("id", chat)
                await self.home.error(uid, chat, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("handler crashed")
            am = getattr(self.hub, "advm", None)
            if am is not None and self._entry:
                am.entry_failed(self._entry[0], self._entry[1], f"{type(e).__name__}: {e}")
            self._entry = None
            await self.hub.monitor.report(e, "טיפול בהודעה/כפתור")
        finally:
            if fast is not None:
                fast.end_callback(cb.get("id"), _ack)
                if _typing is not None and not _typing.done():
                    _typing.cancel()
            ac = getattr(self.hub, "advc", None)
            if ac is not None and self._entry:
                ac.measure(self._entry[0], (time.perf_counter() - _t0) * 1000)          # adv_ops_perf_budget
                if getattr(self, "_entry_uid", None):
                    ac.step(self._entry_uid, self._entry[0], "done")                    # adv_exp_funnels

    # ------------------------------------------------------------------
    async def _panel_nav(self, cb: dict, chat, data: str) -> None:
        from .panelnav import strip
        nav = getattr(self.tg, "nav", None)
        msg = cb.get("message") or {}
        mid = msg.get("message_id")
        text = ""
        if nav is None or not mid:
            text = "אין מסך קודם בתפריט הזה"
        elif not nav.enabled():
            text = "התכונה כבויה כרגע"
            try:                                                    # only our two buttons go; the menu stays
                await self.tg.call("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup=strip(msg.get("reply_markup") or {}))
            except TGError:
                pass
        else:
            text = await nav.press(self.tg, chat, mid, -1 if data == "nv:p" else 1)
        try:
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], **({"text": text} if text else {}))
        except TGError:
            pass

    async def on_callback(self, cb: dict) -> None:
        uid = cb["from"]["id"]
        data = cb.get("data", "")
        chat = (cb.get("message") or {}).get("chat", {}).get("id", uid)
        if features.on("maintenance_mode") and not self.hub.is_admin(uid):
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"],
                               text=str(features.cfg("maintenance_mode", "text"))[:180], show_alert=True)
            return
        if data in ("nv:p", "nv:n"):                                   # 2.29.0 panel_prev_next: the screen before / after
            await self._panel_nav(cb, chat, data)
            return
        owner = regsf.callback_owner(data)
        if owner:
            self._entry, self._entry_uid = (owner, data.split(":")[0][:20]), uid
            am = getattr(self.hub, "advm", None)
            if am is not None:
                am.used(owner)
        if owner and not self.hub.core.policy.effective(uid, owner, "bot"):
            # a button of an idea that was switched off (or an old menu): a polite answer and the stale buttons go
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="התכונה כבויה כרגע")
            mid = (cb.get("message") or {}).get("message_id")
            if mid:
                try:
                    await self.tg.call("editMessageReplyMarkup", chat_id=chat, message_id=mid,
                                       reply_markup={"inline_keyboard": []})
                except TGError:
                    pass
            return
        self._from = cb.get("from") or {}
        if data.startswith("adl:"):                                    # 2.39.0 (ט): its own gate on every button
            return await self.adult_ui.callback(cb)
        if data.startswith("gc:") and self.hub.is_admin(uid):          # 2.39.0 (ד): a genre channel
            return await self.hub.genre_channel.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("gr:") and self.hub.is_admin(uid):          # 2.51.4: what every group is
            return await self.hub.roles.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("crew:") and self.hub.is_admin(uid):        # 2.49.0: 🤖 the storage crew
            if data == "crew:show":
                await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
                return await self.hub.crew.show(chat)
            return await self.hub.crew.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("vc:") and self.hub.is_admin(uid):          # 2.49.0: ⏸ / ▶️ sending to the storage
            return await self.hub.vault_copy.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("ag:"):                                     # 2.43.0: 🍿 what was added
            return await self.hub.added.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("sx:"):                                     # 2.43.0: a series with a missing episode
            return await self.series_callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("hs:"):                                     # 2.42.0: which movie is this file (huge titles)
            return await self.hub.split.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("hb:") and self.hub.is_admin(uid):          # 2.40.4: helper bots
            return await self.hub.helpers.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("rq:") and self.hub.is_admin(uid):          # 2.40.4: the requests banner
            return await self.hub.requests_banner.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("sp:") and self.hub.is_admin(uid):          # 2.40.0: the speed (🐢 / ⚡ / 🚀)
            return await self.hub.speed.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("dd:") and self.hub.is_admin(uid):          # 2.40.0: twins and links in the storage targets
            return await self.hub.dedupe.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("ss:") and self.hub.is_admin(uid):          # 2.39.0 (ו): groups to scan
            return await self.hub.scan_select.callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("sa:") and self.hub.is_admin(uid):          # 2.39.0 (ה): send the whole catalog
            if data.startswith("sa:no"):
                return await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="בסדר")
            return await self.hub.catalog_send.callback(uid, chat, data, cb["id"])
        if data.startswith(("mvg:", "mvgl:")) and self.hub.is_allowed(uid):     # 2.39.0 (a): the genres screen
            return await self.adult_ui.genres_callback(cb)
        if data.startswith("idm:") and self.hub.is_allowed(uid):        # 2.35.0: identify a movie from a picture / video
            return await self.hub.ident.on_callback(uid, chat, data, cb["id"])
        if data.startswith(("vp:", "vr:")):                            # 2.34.0: title posts, the owner's group, genre groups
            return await self.hub.vault_posts.on_callback(uid, chat, data, cb["id"], (cb.get("message") or {}).get("message_id"))
        if data.startswith("vt:"):                                     # 2.31.0: the storage group (admins only)
            dups = getattr(self.hub, "dups", None)
            if dups is not None:
                dups.remember_message(cb["id"], (cb.get("message") or {}).get("message_id"))
            return await self.hub.vault.on_callback(uid, chat, data, cb["id"])
        if data.startswith("lk:") and self.hub.is_allowed(uid):       # 2.31.0: a link sent without a command
            toast = await self.links.on_callback(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith(("rv:", "fr:")) and self.hub.is_admin(uid):    # 2.32.0: review queue, filter rules
            toast = await self.review.on_callback(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("sbg:") and self.hub.is_admin(uid):           # 2.33.0: subtitle groups on / off
            gid = data[4:]
            if gid.lstrip("-").isdigit():
                on = int(gid) not in self.hub.subs.sub_groups()
                self.hub.subs.set_sub_group(int(gid), on)
                await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="✅ נוספה" if on else "הוסרה")
                return await self._subs_groups(chat, "", (cb.get("message") or {}).get("message_id"))
            return await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
        if data.startswith("g2:") and self.hub.is_admin(uid):            # 2.32.0: groups (full scans, search, joins)
            toast = await self.gx2.on_callback(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("gv:"):                                     # 2.31.0: visible genres / 18+ (the owner)
            toast = await self.rui.on_callback(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("cm:") and await self.cmb.callback(uid, chat, data, cb["id"]):
            return
        if data.startswith("nt:") and await self.acb.callback(uid, chat, data, cb["id"]):
            return
        if data.startswith("am:") and await self.amb.callback(uid, chat, data, cb["id"]):
            return
        if data.startswith("av:") and await self.avb.callback(uid, chat, data, cb["id"]):
            return
        if data.startswith("dx:") and features.on("docs_in_bot"):      # wave 8 D: a guide as a file
            import os as _os
            from .devtools import DOCS, ROOT
            name = data[3:] + ".md"
            if name in DOCS and _os.path.exists(_os.path.join(ROOT, name)):
                with open(_os.path.join(ROOT, name), "rb") as f:
                    await self.tg.send_document_bytes(chat, name, f.read(), caption="📄 " + name)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
            return
        if data.startswith("sx:"):                                     # wave 8 C: two-admin approval, consent
            p = data.split(":")
            toast = ""
            if p[1] in ("ok", "no") and len(p) > 2 and self.hub.is_admin(uid):
                toast = self.hub.sec.approve(int(p[2]), uid, p[1] == "ok")
            elif p[1] == "consent":
                self.hub.sec.consent(uid)
                toast = "✅ תודה!"
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=toast[:180])
            return
        if data.startswith("ax:") and self.hub.is_allowed(uid) and await self.axb.callback(uid, chat, data, cb["id"]):
            return
        if data.startswith("uca:") and self.hub.is_admin(uid):      # an access request: approve / refuse
            from .registry import RegistryError
            from .registry.notify import tell_decision
            _, rid, ans = (data.split(":") + ["", ""])[:3]
            try:
                r = self.hub.core.ucx.decide(int(rid), ans in ("y", "a"), uid, "arrange" if ans == "a" else "hide")
                toast = "כבר טופל" if r.get("already") else ("אושר" if r["status"] == "approved" else "נדחה")
                if not r.get("already"):
                    await tell_decision(self.hub, r)
            except (RegistryError, ValueError) as e:
                toast = str(e)[:150]
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
            mid = (cb.get("message") or {}).get("message_id")
            if mid:
                try:
                    await self.tg.call("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup={"inline_keyboard": []})
                except TGError:
                    pass
            return
        if data.startswith("ntc:") and self.hub.is_allowed(uid):     # "קראתי" on a forced notice
            try:
                self.hub.core.ucx.ack(uid, int(data[4:]))
            except ValueError:
                pass
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="תודה")
            mid = (cb.get("message") or {}).get("message_id")
            if mid:
                try:
                    await self.tg.call("editMessageReplyMarkup", chat_id=chat, message_id=mid, reply_markup={"inline_keyboard": []})
                except TGError:
                    pass
            return
        if data.startswith("mpl:") and self.hub.is_allowed(uid):    # save / join a shared playlist
            _, act, tok = (data.split(":", 2) + ["", ""])[:3]
            try:
                x = self.hub.music.x
                x.save_shared(uid, tok) if act == "s" else x.join(uid, tok)
                toast = "נשמר אצלך ✅" if act == "s" else "הצטרפת לעריכה 🤝"
            except ValueError as e:
                toast = str(e)[:150]
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=toast)
            return
        if data.startswith("my:") and self.hub.is_allowed(uid):
            toast = await self.my_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("lg:") and self.hub.is_admin(uid):
            toast = await self.remote.on_login_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("ph:") and self.hub.is_admin(uid):
            toast = await self.phone_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("phm:") and self.hub.is_admin(uid):
            toast = await self.phone_ui.on_manual_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("ad:") and self.hub.is_admin(uid):
            toast = await self.admin.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("ak:") and self.hub.is_allowed(uid) and self.hub.apk.can_use(uid):
            toast = await self.apk_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("cr:") and self.hub.is_admin(uid):
            toast = await self.coderepo_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("mu:") and self.hub.is_admin(uid):
            toast = await self.music_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("sc:") and self.hub.is_admin(uid):
            toast = await self.stores.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("st:") and self.hub.is_admin(uid):
            toast = await self.selftest_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith(("cj:", "hm:", "hp:")) and self.hub.is_allowed(uid):
            toast = await self.home_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("al:"):
            toast = await self.app_login_answer(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith(("dl:", "dp:")) and self.hub.is_allowed(uid):
            toast = await self.dl_ui.on_callback(uid, chat, data, (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("up:") and self.hub.is_admin(uid):
            toast = await self.update_ui.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("h:") and self.hub.is_allowed(uid):
            await self.history_callback(uid, chat, data[2:])
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
            return
        if data.startswith("sd:") and self.hub.is_admin(uid):
            toast = await self.hub.selfdev.on_callback(uid, chat, data)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith("x:") and self.hub.is_allowed(uid):
            _, plugin, payload = (data.split(":", 2) + [""])[:3]
            await self.hub.plugins.dispatch_callback(plugin, uid, chat, payload)
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
            return
        if data.startswith("m:") and self.hub.is_allowed(uid):
            await self.menu_action(uid, chat, data[2:])
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])
            return
        if data.startswith("mdl:") and self.hub.is_allowed(uid):
            toast = await self.model_pick(uid, chat, data[4:], (cb.get("message") or {}).get("message_id"))
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=(toast or "")[:180])
            return
        if data.startswith(("mvq:", "mvk:", "mvc:", "mvr:")) and self.hub.is_allowed(uid):
            return await self.mv_extra.on_callback(uid, chat, data, cb["id"])
        if data.startswith(("mv:", "mvs:", "mvss:", "mvl:")) and self.hub.is_allowed(uid):
            await self.movie_callback(uid, chat, data, cb["id"])
            return
        if data.startswith("send:") and self.hub.is_allowed(uid):
            try:
                name = await filelib.send_file(self.tg, self.hub.db, int(data[5:]), uid, self.s.send_mode)
                await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"], text=f"נשלח: {name[:100]}")
            except (LookupError, TGError):
                await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"],
                                   text="לא הצלחתי לשלוח. ייתכן שהקובץ הוסר.", show_alert=True)
        else:
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"])

    async def _forced_notices(self, uid: int, chat: int) -> None:
        """adv_uc_forced_notices: a notice nobody can hide, shown until the user taps "קראתי" (again after 10 min)."""
        try:
            pend = self.hub.core.ucx.pending_notices(uid)
        except Exception:  # noqa: BLE001 - never block a message because of this
            return
        if wave3.muted(self.hub.db, uid):
            return
        shown = self.__dict__.setdefault("_notice_shown", {})
        for n in pend[:2]:
            if time.time() - shown.get((uid, n["id"]), 0) < 600:
                continue
            shown[(uid, n["id"])] = time.time()
            await self.tg.send_message(chat, "📢 " + n["text"],
                                       reply_markup={"inline_keyboard": [[{"text": "✅ קראתי", "callback_data": f"ntc:{n['id']}"}]]})

    async def on_message(self, m: dict) -> None:
        if m["chat"]["type"] != "private":
            if m["chat"]["type"] in ("group", "supergroup") and (m.get("text") or "").startswith("/"):
                await self.hub.community.on_group(m)     # group_bot_commands: /movie in a group
            elif m["chat"]["type"] in ("group", "supergroup") and features.on("ai_group_mode"):
                await self.group_ai(m)                   # wave 8: the assistant answers when it is mentioned
            return
        uid = m["from"]["id"]
        chat = m["chat"]["id"]
        text = (m.get("text") or "").strip()
        caption = (m.get("caption") or "").strip()

        if features.on("maintenance_mode") and not self.hub.is_admin(uid):
            await self.tg.send_message(chat, features.cfg("maintenance_mode", "text"))
            return
        if self.hub.admin.is_blocked(uid) and not self.hub.is_owner(uid):     # user_block: no access request either
            await self.tg.send_message(chat, self.hub.admin.text("blocked"))
            return
        if not self.hub.is_allowed(uid):
            await self.tg.send_message(chat, self.hub.admin.text("not_allowed"))
            await self.remote.access_request(m)
            return
        await self._forced_notices(uid, chat)
        try:                                              # wave 6: users, streaks, badges, invites, welcome back
            await self.hub.community.on_private(uid, m.get("from") or {}, text,
                                                lambda t, mk=None: self.tg.send_message(chat, t, **({"reply_markup": mk} if mk else {})))
        except Exception as e:  # noqa: BLE001 - never blocks the message itself
            log.warning("community: %s", e)

        if m.get("voice") and features.on("voice_command"):             # wave 8: speak instead of typing
            try:
                data = await self.tg.download(m["voice"]["file_id"])
                said = await self.hub.aix.transcribe(data, m["voice"].get("mime_type") or "audio/ogg")
            except Exception as e:  # noqa: BLE001
                return await self.tg.send_message(chat, f"🎙 לא הצלחתי להבין את ההקלטה. {e}")
            if not said:
                return await self.tg.send_message(chat, "🎙 לא נשמע כלום בהקלטה.")
            await self.tg.send_message(chat, f"🎙 \"{said[:300]}\"")
            return await self.ai(uid, chat, said)
        if (m.get("photo") or m.get("video") or m.get("animation") or m.get("document")) and not self.apk_ui.flows.get(uid) \
                and self.hub.is_allowed(uid) and await self.hub.ident.offer(uid, chat, m):      # 2.35.0: "🔎 לבדוק איזה סרט זה?"
            return
        if m.get("photo") and not caption and features.on("ai_image_understand") and not self.apk_ui.flows.get(uid):
            caption = "/poster"                                          # wave 8: any photo is read as a poster
        if m.get("photo") and caption.split()[:1] == ["/poster"] and (features.on("image_search_poster") or features.on("ai_image_understand")):
            from .movies.search_web import poster_title
            try:
                data = await self.tg.download(m["photo"][-1]["file_id"])
            except Exception:  # noqa: BLE001
                return await self.tg.send_message(chat, "❌ לא הצלחתי להוריד את התמונה.")
            title = await poster_title(self.hub, "image/jpeg", data)
            if not title:
                return await self.tg.send_message(chat, "🤔 לא זיהיתי את הכותר בתמונה. נסו צילום ברור יותר של הפוסטר.")
            await self.tg.send_message(chat, f"🖼 נראה כמו: {title}")
            return await self.movies_search(uid, chat, title)
        if self.hub.is_admin(uid) and m.get("audio") and caption.startswith("/replace") and features.on("replace_song_file"):
            arg = caption.split()[1] if len(caption.split()) > 1 else ""
            try:
                self.hub.music.x.replace_file(int(arg), m["audio"], chat, m["message_id"])
                return await self.tg.send_message(chat, f"✅ הקובץ של שיר {arg} הוחלף.")
            except (ValueError, TypeError) as e:
                return await self.tg.send_message(chat, f"❌ {e}. שימוש: קובץ שמע עם הכיתוב /replace מספר_השיר")
        if self.hub.is_admin(uid) and m.get("contact"):          # "send my number" button of /login
            return await self.remote.handle_contact(uid, chat, m["contact"])
        if self.hub.is_admin(uid) and text and self.pending.get(uid, "").startswith("login_") \
                and not text.startswith("/"):                   # api id/hash, phone, code or 2FA password: never left in the chat
            return await self.remote.handle_text(uid, chat, self.pending[uid], text, m["message_id"])
        if self.hub.is_admin(uid) and text and self.pending.get(uid, "").startswith("hs_name:") and not text.startswith("/"):
            sid = int(self.pending.pop(uid).split(":")[1] or 0)  # 2.51.4: the name typed for "❓ איזה סרט זה?"
            return await self.hub.split.on_name(uid, chat, sid, text)

        # a group file your own account re-sent for the movie catalog: handled silently
        if self.hub.is_admin(uid) and filelib.extract_media(m) and "⟦gm:" in caption:
            await self.hub.movies.on_bridge(m)
            return
        if self.hub.is_admin(uid) and (m.get("audio") or m.get("document")) and "⟦mu:" in caption:
            await self.hub.music.on_bridge(m)            # a group song your account brought for the song library
            try:
                await self.tg.call("deleteMessage", chat_id=chat, message_id=m["message_id"])
            except TGError:
                pass
            return

        # APK factory wizard: the zip, the icon picture or a typed answer it is waiting for
        if self.apk_ui.flows.get(uid):
            if (m.get("document") or m.get("photo")) and self.apk_ui.wants_media(uid):
                return await self.apk_ui.on_media(uid, chat, m)
            if text and not text.startswith("/") and text not in LABELS and self.apk_ui.wants_text(uid):
                return await self.apk_ui.on_text(uid, chat, text)

        # 📦 storage channels: a post forwarded from the channel picks it
        if self.hub.is_admin(uid) and self.stores.wants_forward(uid, m):
            return await self.stores.on_forward(uid, chat, m)
        if self.hub.is_admin(uid) and self.music_ui.wants_forward(uid, m):
            return await self.music_ui.on_forward(uid, chat, m)

        # a new version of the bot itself (tg-free-hub (x.y.z).zip, or any zip with the caption /update)
        if self.hub.is_admin(uid) and self.update_ui.is_update_file(m):
            return await self.update_ui.received(uid, chat, m)

        # admin uploads: restore or index
        if self.hub.is_admin(uid) and filelib.extract_media(m):
            if caption.startswith("/restore"):
                return await self.restore(chat, m)
            media = filelib.extract_media(m)
            if caption.startswith("/addcode") or (media["name"].endswith(".py") and caption.startswith("/addcode")):
                if media["size"] > 60_000:
                    return await self._send(chat, "❌ הקובץ גדול מדי (עד 60KB).")
                code = (await self.tg.download(media["file_id"])).decode("utf-8", "replace")
                parts = caption.split()
                name = parts[1] if len(parts) > 1 else os.path.splitext(media["name"])[0]
                return await self.hub.selfdev.cmd_addcode(uid, chat, name, code)
            added = filelib.index_message(self.hub.db, m)
            await self.tg.send_message(chat, f"✅ נוסף לאינדקס: {added['name']} ({filelib.human_size(added['size'])})"
                                       if added else "ℹ️ הקובץ כבר קיים באינדקס.")
            return

        # 2.36.0: an AI key pasted alone (gsk_ ... / Cloudflare cfut_ ... and its Account ID in a separate message)
        if self.hub.is_admin(uid) and text and self.keypaste.wants(uid, text):
            return await self.keypaste.handle(uid, chat, text, m["message_id"])

        if text in LABELS:
            self.pending.pop(uid, None)
            self.apk_ui.cancel(uid)
            await self.home.maybe_new_keyboard(uid, chat)   # an older keyboard (2.50.0: any): the new one, once
            await self.label_action(uid, chat, LABELS[text], m.get("from") or {})
            await self._tidy(chat, m)
            return
        if text.startswith("/"):
            self.pending.pop(uid, None)
            if text.lower().split()[0].split("@")[0] not in ("/apk", "/github"):
                self.apk_ui.cancel(uid)
            self._from = m.get("from") or {}
            self._msg_id = int(m.get("message_id") or 0)     # 2.40.4: /addhelper deletes the message with the token
            await self.command(uid, chat, text)
            await self._tidy(chat, m)          # secrets first of all, but every command: the chat keeps only answers
            return
        if text and uid in self.pending:
            await self.pending_action(uid, chat, self.pending.pop(uid), text)
            await self._tidy(chat, m)
            return
        if text and await self.apk_ui.maybe_upgrade_by_name(uid, chat, text):   # "שדרג את X: ..."
            return
        if text and self.links.wants(uid, text):                  # 2.31.0 link_ask: "⬇️ להוריד?"
            return await self.links.ask(uid, chat, text)
        if text:
            return await self.ai(uid, chat, text)

    async def _tidy(self, chat: int, m: dict) -> None:
        """The user's own command / button message is deleted once it was handled."""
        try:
            await self.tg.call("deleteMessage", chat_id=chat, message_id=m["message_id"])
        except (TGError, KeyError):
            pass

    async def home_callback(self, uid: int, chat: int, data: str) -> str:
        if data.startswith("cj:"):
            return await self.home.on_job_callback(uid, chat, data)
        if data.startswith("hp:"):
            await self.home.help(uid, chat, data[3:] or "home")
            return ""
        act = data[3:]
        if act == "last":                                  # last_chat_memory: "↩️ להמשיך"
            last = wave3.last(self.hub.db, uid)
            if last:
                await self.command(uid, chat, last)
            return ""
        if act == "hidekb" and features.on("hide_keyboard"):
            await self.tg.send_message(chat, "⌨️ המקלדת הוסתרה.", reply_markup={"remove_keyboard": True})
            await self.tg.send_message(chat, "כדי להחזיר אותה:", reply_markup={"inline_keyboard": [[{"text": "⌨️ החזרת המקלדת", "callback_data": "hm:showkb"}]]})
            return "הוסתרה"
        if act == "surprise":
            await self.command(uid, chat, "/surprise")
            return ""
        if act == "showkb":
            await self.home.give_keyboard(uid, chat, "⌨️ המקלדת חזרה.")
            return ""
        if act == "home":
            await self.home.home(uid, chat)
        elif act == "reset":
            self.hub.reset_history(uid)
            return "🧹 התחלנו שיחה חדשה"
        else:
            await self.label_action(uid, chat, act)
        return ""

    # ------------------------------------------------------------------
    def main_keyboard(self, admin: bool, apk: bool | None = None) -> dict:
        """2.50.0: the same short keyboard everywhere (the login messages gave back the old long one)."""
        return self.home.keyboard(admin)

    def old_main_keyboard(self, admin: bool, apk: bool | None = None) -> dict:
        rows = [[{"text": BTN_MOVIES}, {"text": BTN_MUSIC}], [{"text": BTN_SEARCH}, {"text": BTN_AI}],
                [{"text": BTN_VIDEO}, {"text": BTN_DL}], [{"text": BTN_JOBS}, {"text": BTN_HIST}]]
        rows.append([{"text": BTN_MODEL}, {"text": BTN_APK}] if (admin if apk is None else apk) else [{"text": BTN_MODEL}])
        rows.append([{"text": BTN_ADMIN}, {"text": BTN_HELP}] if admin else [{"text": BTN_MENU}, {"text": BTN_HELP}])
        if admin and self.s.phone_enabled:
            rows.append([{"text": BTN_PHONE}, {"text": BTN_STOP}])
        return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True,
                "input_field_placeholder": "כתוב שאלה או לחץ על כפתור…"}

    async def label_action(self, uid: int, chat: int, action: str, who: dict | None = None) -> None:
        admin = self.hub.is_admin(uid)
        if action == "search":
            self.pending[uid] = "search"
            return await self._send(chat, "🔎 חיפוש קבצים\nכתבו שם או חלק מהשם של הקובץ או הסרטון.",
                                    reply_markup={"inline_keyboard": [[{"text": "⬅️ ביטול", "callback_data": "hm:more"}]]})
        if action == "ai":
            return await self.home.ai_hint(chat)
        if action == "video":
            self.pending[uid] = "video"
            return await self._send(chat, "🎬 סרטון עם AI\nעל מה יהיה הסרטון? כתבו נושא, למשל: 5 עובדות על החלל",
                                    reply_markup={"inline_keyboard": [[{"text": "⬅️ ביטול", "callback_data": "hm:more"}]]})
        if action == "download":
            if (self.s.download_admin_only and not admin) or not self.s.enable_downloads:
                return await self._send(chat, "⬇️ הורדה מקישורים זמינה למנהלים בלבד." if self.s.enable_downloads
                                        else "⬇️ ההורדות כבויות כרגע.")
            self.pending[uid] = "download"
            from . import prefs as dlprefs
            p = dlprefs.get(self.hub, uid)
            return await self._send(chat, "⬇️ הורדות\nשלחו קישור (יוטיוב, טיקטוק, אינסטגרם, קובץ ישיר…) ואוריד אותו.\n"
                                          f"ברירת המחדל: וידאו {dlprefs.QUALITY_HE.get(p['video'], p['video'])} · "
                                          f"שמע {dlprefs.audio_label(p['audio'], p['bitrate'])}",
                                    reply_markup={"inline_keyboard": [[{"text": "⚙️ איכות ופורמט", "callback_data": "dp:open"},
                                                                       {"text": "📋 המשימות שלי", "callback_data": "cj:all"}]]})
        if action == "jobs":
            return await self.home.jobs(uid, chat)
        if action == "more":
            return await self.home.more(uid, chat)
        if action == "help":
            return await self.home.help(uid, chat)
        if action == "home":
            return await self.home.home(uid, chat)
        if action == "history":
            return await self.history_screen(uid, chat)
        if action == "movies":
            return await self.movies_home(uid, chat)
        if action == "model":
            return await self.model_menu(uid, chat)
        if action == "apk":
            return await self.apk_ui.home(uid, chat)
        if action == "music":
            return await self.music_ui.home(uid, chat)
        if action == "admin":
            return await (self.admin.home(chat) if admin else self._send(chat, "⚙️ מסך הניהול למנהלים בלבד."))
        if action == "menu":
            return await self.home.more(uid, chat)
        if action in ("phone", "stop"):
            if not admin:
                return await self._send(chat, "📱 שליטה בטלפון למנהלים בלבד.")
            if action == "stop":
                await self.hub.phone.stop("עצירת חירום מהמקלדת")
                return await self._send(chat, "🛑 עצרתי. לסוכן אין שליטה במכשיר.")
            return await self.phone_ui.menu(chat)
        return await self.home.help(uid, chat)

    async def _subs_groups(self, chat: int, rest: str, mid: int | None = None) -> None:
        """/subsgroups: the Telegram groups the account asks "#תרגום <name>" in, picked from the account's groups
        (buttons), or /subsgroups add|remove <id>."""
        subs = self.hub.subs
        act, _, arg = rest.strip().partition(" ")
        if act in ("add", "remove", "הוסף", "הסר") and arg.strip().lstrip("-").isdigit():
            subs.set_sub_group(int(arg.strip()), act in ("add", "הוסף"))
        chosen = set(subs.sub_groups())
        rows_db = self.hub.db.q("SELECT chat_id, title FROM tg_groups ORDER BY title LIMIT 40")
        known = {r["chat_id"]: r["title"] or str(r["chat_id"]) for r in rows_db}
        for g in chosen:
            known.setdefault(g, str(g))
        kb = [[{"text": ("✅ " if g in chosen else "▫️ ") + t[:40], "callback_data": f"sbg:{g}"}]
              for g, t in sorted(known.items(), key=lambda x: (x[0] not in chosen, x[1]))][:40]
        on = "פועל" if features.on("subs_groups") else "כבוי (אפשר להפעיל ב-/new)"
        text = (f"💬 קבוצות כתוביות · {on}\nנבחרו: {len(chosen)}\n\n"
                "לחיצה על קבוצה מוסיפה או מסירה אותה. כשאין כתוביות (או כשמבקשים), החשבון כותב בקבוצות שנבחרו #תרגום "
                "עם שם הכותר, והקבצים שעונים נשמרים ב-💬.\n"
                "קבוצה שלא ברשימה: /subsgroups add <מזהה הקבוצה>")
        if not known:
            text += "\n\nעוד אין קבוצות ברשימה: חברו את החשבון והוסיפו קבוצות מקור."
        if mid:
            try:
                return await self.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text,
                                          reply_markup={"inline_keyboard": kb})
            except TGError:
                pass
        await self._send(chat, text, reply_markup={"inline_keyboard": kb})

    async def pending_action(self, uid: int, chat: int, kind: str, text: str) -> None:
        if kind.startswith("nt_") and await self.acb.pending(uid, chat, kind, text):
            return
        if kind.startswith("mv_rename:"):                                    # 2.33.0: ✏️ / 🚩 a title's name
            return await self.mv_extra.rename_typed(uid, chat, int(kind.split(":")[1]), text)
        if kind.startswith("rv_title:") and self.hub.is_admin(uid):          # 2.32.0: the right title for a file
            return await self.review.typed_title(uid, chat, int(kind.split(":")[1]), text)
        if kind == "feedback":
            return await self.command(uid, chat, "/feedback " + text)
        if kind == "search":
            return await self.command(uid, chat, "/search " + text)
        if kind == "movies":
            wave3.remember(self.hub.db, uid, "/movies " + text)
            return await self.movies_search(uid, chat, text)
        if kind == "phone_goal":
            return await self.phone_start(chat, text)
        if kind == "phone_guide":
            try:
                await self.hub.phone.guide(text)
                return await self._send(chat, "✅ קיבלתי את ההנחיה.")
            except PhoneError as e:
                return await self._send(chat, f"❌ {e}")
        jobs = self.hub.jobs
        if kind == "download":
            words = text.split()
            return await self.dl_ui.ask_or_start(uid, chat, words[0], parse_dl_args(words[1:]))
        try:
            jobs.start_video(uid, text, "he", 6)            # its live card shows up by itself
        except (JobError, MediaError) as e:
            return await self.home.error(uid, chat, str(e))
        await self.hub.cards.drop_screen(chat)

    # ------------------------------------------------------------------ signing in to the app outside Telegram
    async def app_login_ask(self, uid: int, chat: int, code: str) -> None:
        row = applogin.pending(self.hub.db, code)
        if not row:
            return await self._send(chat, "⌛ בקשת הכניסה הזו פגה. פתחו את האפליקציה ולחצו שוב \"כניסה דרך טלגרם\".")
        await self._send(chat, "📲 בקשת כניסה לאפליקציה (סרטים / מוזיקה) מחוץ לטלגרם.\n"
                               "לאשר? אם זה לא אתם, לחצו לא.",
                         reply_markup={"inline_keyboard": [[{"text": "✅ כן, זה אני", "callback_data": f"al:ok:{row['code']}"},
                                                            {"text": "❌ לא", "callback_data": f"al:no:{row['code']}"}]]})

    async def app_login_answer(self, uid: int, chat: int, data: str, msg_id: int | None) -> str:
        _, act, code = (data.split(":", 2) + ["", ""])[:3]
        ok = act == "ok" and self.hub.is_allowed(uid)
        if not applogin.answer(self.hub.db, code, uid, ok):
            text, toast = "⌛ הבקשה פגה. התחילו כניסה מחדש באפליקציה.", "פג תוקף"
        elif ok:
            text, toast = "✅ אושר. חזרו לאפליקציה: היא נכנסת לבד תוך כמה שניות.", "אושר"
        else:
            text, toast = "🚫 הכניסה נדחתה.", "נדחה"
        if msg_id:
            try:
                await self.tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                return toast
            except TGError:
                pass
        await self._send(chat, text)
        return toast

    async def history_screen(self, uid: int, chat: int, n: int = 10) -> None:
        rows = conversations.messages(self.hub.db, uid, n)
        total = conversations.count(self.hub.db, uid)
        await self._send(chat, f"💬 ההיסטוריה שלך ({total:,} הודעות שמורות). האחרונות:\n\n" + conversations.render(rows),
                         reply_markup={"inline_keyboard": [[{"text": "📤 ייצוא לקובץ", "callback_data": "h:export"},
                                                            {"text": "🗑 מחיקת ההיסטוריה שלי", "callback_data": "h:forget"}]]})

    async def history_callback(self, uid: int, chat: int, action: str) -> None:
        if action == "export":
            await self.tg.send_document_bytes(chat, "my_chat_history.json", conversations.export_json(self.hub.db, uid),
                                              "ההיסטוריה שלך")
        elif action == "forget":
            await self._send(chat, "⚠️ למחוק את כל ההיסטוריה שלך מול הבוט? אי אפשר לבטל.",
                             reply_markup={"inline_keyboard": [[{"text": "✅ כן, מחק הכול", "callback_data": "h:forgetyes"},
                                                                {"text": "❌ ביטול", "callback_data": "h:cancel"}]]})
        elif action == "forgetyes":
            n = conversations.forget(self.hub.db, uid)
            if features.on("privacy_forget_me"):                # wave 8: everything personal, not only the chat
                self.hub.reset_history(uid)
                more = self.hub.sec.forget(uid)
                return await self._send(chat, f"🗑 נמחקו {n} הודעות ועוד {sum(more.values())} רשומות אישיות "
                                              f"({len(more)} סוגים: היסטוריה, רשימות, חיפושים, התראות…). החשבון עצמו נשאר.")
            await self._send(chat, f"🗑 נמחקו {n} הודעות.")
        else:
            await self._send(chat, "בוטל.")
    async def command(self, uid: int, chat: int, text: str) -> None:
        parts = text.split(None, 1)
        cmd = parts[0].split("@")[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        admin = self.hub.is_admin(uid)

        if features.on("bot_aliases") and cmd in wave3.ALIASES:       # /s /r /m …
            cmd = wave3.ALIASES[cmd]
        if rest and cmd in ("/search", "/movies", "/dl", "/music"):
            wave3.remember(self.hub.db, uid, f"{cmd} {rest}")
        if cmd == "/adult":                                            # 2.39.0 (ט): @yy15yy26 only, by username
            return await self.adult_ui.command(uid, chat, getattr(self, "_from", None) or {})
        owner = regsf.command_owner(cmd[1:])
        if owner and not self.hub.core.policy.effective(uid, owner, "bot"):
            return await self._send(chat, "התכונה כבויה כרגע.")
        if owner:
            self._entry, self._entry_uid = (owner, cmd[1:]), uid
            am = getattr(self.hub, "advm", None)
            if am is not None:
                am.used(owner)
                if am.broken(owner, cmd[1:]) and not admin:                 # adv_adapt_self_heal
                    return await self._send(chat, "הפקודה הזו מושבתת זמנית בגלל תקלה. המנהל קיבל הודעה.")
            ac = getattr(self.hub, "advc", None)
            if ac is not None:
                if not ac.allow(owner, f"u{uid}"):                         # adv_ops_rate_by_feature
                    return await self._send(chat, "יותר מדי בקשות לתכונה הזו. נסו שוב בעוד דקה.")
                ac.step(uid, owner, "tap")
                await self.avb.after_command(uid, chat, owner)              # adv_exp_feedback_inline (once)
        if cmd in ("/genres", "/restricted") and self.hub.restrict.is_owner(uid):     # 2.31.0: the owner's settings
            if cmd == "/restricted" and rest:
                return await self.rui.command(uid, chat, rest)
            return await self.rui.screen(uid, chat, "adult" if cmd == "/restricted" else "genres")
        if cmd == "/review" and admin and features.on("movie_accuracy"):        # 2.32.0
            return await self.review.screen(uid, chat, "song" if rest.strip() in ("songs", "שירים", "music") else "movie")
        if cmd == "/filters" and admin and features.on("movie_accuracy"):
            return await self.review.rules_screen(chat)
        if cmd in ("/fullscan", "/autojoin", "/scanaccount", "/setscansession", "/scanlogin", "/scanlink", "/scanqr") and admin:
            return await self.gx2.command(uid, chat, cmd, rest)
        if cmd == "/subslang":                                         # 2.33.0: the subtitle language for this user
            lang = (rest.strip().lower() or "")[:5]
            names = {"he": "עברית", "en": "אנגלית", "ar": "ערבית", "ru": "רוסית", "fr": "צרפתית", "es": "ספרדית"}
            if lang not in names:
                cur = self.hub.db.meta_get(f"subs_lang:{uid}", "he") or "he"
                return await self._send(chat, f"💬 שפת הכתוביות שלך: {names.get(cur, cur)}.\nלשינוי: /subslang en (או he, ar, ru, fr, es)")
            self.hub.db.meta_set(f"subs_lang:{uid}", lang)
            return await self._send(chat, f"✅ שפת הכתוביות שלך: {names[lang]}.")
        if cmd == "/mirrors" and admin and features.on("genre_mirror"):   # 2.34.0: groups of chosen genres
            ms = self.hub.vault_posts.mirrors()
            if not ms:
                return await self._send(chat, "🎭 עוד אין קבוצות של ז'אנרים.\nהוסיפו אותי כמנהל בקבוצה, ובשאלה שתגיע בחרו "
                                              "\"🎭 קבוצה של ז'אנרים נבחרים\".")
            for m in ms:
                await self.hub.vault_posts.mirror_screen(chat, m["chat_id"])
            return
        if cmd == "/copystatus" and admin and features.on("vault_bg_copy"):   # 2.34.0: the background copy
            vc = self.hub.vault_copy
            return await self._send(chat, vc.status_text() + "\n(‎/speed למהירות. התקרה היומית של החשבון האישי: "
                                          "⚙️ ניהול ← 🧩 תכונות ← vault_bg_copy)",
                                    reply_markup={"inline_keyboard": [[vc.pause_button()]]})   # 2.49.0
        if cmd == "/added" and admin:                                    # 2.43.0: 🍿 what was added
            if rest.strip() == "now":                           # the ones waiting until they are whole
                n = await self.hub.added.send(force=True, waiting=True)
                return await self._send(chat, f"✅ נשלחו {n:,} כותרים ל-📣" if n else "אין משהו חדש לשלוח.")
            return await self.hub.added.show(chat)
        if cmd == "/series" and admin:                                   # 2.43.0: series with a missing episode
            return await self.series_admin(chat, 0)
        if cmd == "/helpers" and admin and features.on("helper_bots"):   # 2.40.4
            return await self.hub.helpers.show(chat)
        if cmd == "/addhelper" and admin and features.on("helper_bots"):
            return await self.hub.helpers.command(uid, chat, int(getattr(self, "_msg_id", 0) or 0), rest)
        if cmd == "/speed" and admin and features.on("vault_speed"):     # 2.40.0
            return await self.hub.speed.show(chat)
        if cmd == "/dedupe" and admin and (features.on("vault_smart_dedupe") or features.on("caption_links_clean")):
            return await self.hub.dedupe.show(chat)
        if cmd == "/subsgroups" and admin:                             # 2.33.0 subs_groups: where to ask for subtitles
            return await self._subs_groups(chat, rest)
        if cmd == "/running" and admin:                                # 2.31.0 running_card
            from .running import show
            return await show(self.hub, chat)
        if cmd == "/my":
            return await self.my_ui.screen(uid, chat)
        if await self.cmb.command(uid, chat, cmd, rest):
            return
        if cmd == "/docs" and features.on("docs_in_bot"):              # wave 8: the guides, inside the bot
            docs = self.hub.dev.docs()
            rows = [[{"text": f"📄 {d['title'][:40]}", "callback_data": f"dx:{d['name'][:-3]}"}] for d in docs]
            return await self._send(chat, "📚 המדריכים של הבוט (לחיצה שולחת את הקובץ):" if docs else "אין מדריכים.", reply_markup={"inline_keyboard": rows})
        if cmd == "/examples" and features.on("plugin_examples") and self.hub.is_admin(uid):
            for x in self.hub.dev.examples():
                await self.tg.send_document_bytes(chat, f"{x['name']}.py", x["code"].encode("utf-8"),
                                                  caption=f"🧩 {x['doc']}\nלהתקנה: שלחו את הקובץ חזרה עם הכיתוב /addcode {x['name']}")
            return
        if await self.amb.command(uid, chat, cmd, rest):
            return
        if await self.avb.command(uid, chat, cmd, rest):
            return
        if await self.axb.command(uid, chat, cmd, rest):
            return
        if await self.acb.command(uid, chat, cmd, rest):
            return
        if cmd == "/start" and re.fullmatch(r"mv_\d+(_s\d+)?", rest):              # a link to a title (or one season)
            mid, _, season = rest[3:].partition("_s")
            if season and features.on("season_deeplink"):
                return await self.movie_callback(uid, chat, f"mvss:{mid}:{season}", None)
            return await self.movie_callback(uid, chat, f"mv:{mid}", None)
        if cmd in ("/mylist", "/request", "/sent", "/kids") and await self.mv_extra.command(uid, chat, cmd, rest):
            return
        if cmd == "/start" and re.fullmatch(r"sg_\d+(_t\d+)?", rest) and features.on("song_share_link"):   # a song link
            tid = int(rest[3:].split("_t")[0])
            mu = self.hub.music
            r = mu.row(tid)
            if not r:
                return await self._send(chat, "השיר לא נמצא.")
            if self.s.public_url:
                at = rest.split("_t")[1] if "_t" in rest and features.on("song_link_time") else ""
                url = f"{self.s.public_url}/music.html#t={tid}" + (f"&at={at}" if at else "")
                await self._send(chat, f"🎵 {r['title']} · {r['artist']}", reply_markup={"inline_keyboard": [[{"text": "▶️ לנגן", "web_app": {"url": url}}]]})
            if r["status"] == "ready":
                await mu.send_to_chat(uid, tid)
            return
        if cmd == "/start" and rest.startswith("pl_") and features.on("playlist_share"):          # a shared playlist
            tok = rest[3:]
            try:
                sh = self.hub.music.x.shared(tok)
            except ValueError as e:
                return await self._send(chat, f"❌ {e}")
            rows = [[{"text": "💾 שמור אצלי", "callback_data": f"mpl:s:{tok}"[:64]}]]
            if features.on("collab_playlist"):
                rows[0].append({"text": "🤝 הצטרף לעריכה", "callback_data": f"mpl:j:{tok}"[:64]})
            return await self._send(chat, f"🎶 פלייליסט ששיתפו איתך: {sh['name']} ({len(sh['rows'])} שירים)", reply_markup={"inline_keyboard": rows})
        if cmd == "/replace" and admin and features.on("replace_song_file"):
            return await self._send(chat, "שולחים את קובץ השיר הנכון, ובכיתוב: /replace מספר_השיר")
        if cmd == "/surprise" and features.on("surprise_me"):
            r = wave3.surprise(self.hub.db, uid)
            if not r:
                return await self._send(chat, "🎲 אין עוד מה להציע: קיבלת כבר הכל! 🎉")
            return await self.movie_callback(uid, chat, f"mv:{r['id']}", None)
        if cmd == "/dnd" and features.on("bot_dnd"):
            if rest in ("off", "כבוי", "0"):
                wave3.set_dnd(self.hub.db, uid, 0)
                return await self._send(chat, "🔔 ההשתקה בוטלה.")
            try:
                hours = float(rest or 3)
            except ValueError:
                return await self._send(chat, "שימוש: /dnd 3 (שעות) או /dnd off")
            wave3.set_dnd(self.hub.db, uid, hours)
            return await self._send(chat, f"🔕 הבוט לא ישלח לך הודעות יזומות ב-{hours:g} השעות הקרובות. מה שתבקש יענה כרגיל. ביטול: /dnd off")
        if cmd == "/feedback" and features.on("quick_feedback_btn"):
            text = " ".join(rest.split())[:1000]
            if len(text) < 2:
                self.pending[uid] = "feedback"
                return await self._send(chat, "💬 מה תרצו לספר? כתבו בהודעה אחת, והיא תגיע למנהל.")
            await self.hub.notify_admins(f"💬 משוב ממשתמש {uid}:\n{text}")
            return await self._send(chat, self.hub.admin.text("feedback_thanks"))
        if cmd == "/notice" and admin:
            from .registry import RegistryError
            if not rest:
                act = self.hub.core.ucx.notices()
                return await self._send(chat, "📢 הודעות חובה פעילות:\n" + ("\n".join(f"#{n['id']} · {n['acks']} קראו · {n['text'][:80]}" for n in act)
                                                                         if act else "אין.") + "\n\nחדשה: /notice הטקסט · סיום: /notice end מספר")
            if rest.startswith("end "):
                self.hub.core.ucx.end_notice(int(rest[4:].strip() or 0)) if rest[4:].strip().isdigit() else None
                return await self._send(chat, "ההודעה הסתיימה.")
            try:
                n = self.hub.core.ucx.add_notice(rest, uid)
            except RegistryError as e:
                return await self._send(chat, f"❌ {e}")
            return await self._send(chat, f"📢 הודעה #{n['id']} תוצג לכל המשתמשים עד שיאשרו שקראו.")
        if cmd == "/menu":
            return await self.home.more(uid, chat)
        if cmd == "/history":
            return await self.history_screen(uid, chat, int(rest) if rest.isdigit() else 10)
        if cmd == "/forgetme":
            return await self.history_callback(uid, chat, "forget")
        if cmd == "/mydata" and features.on("data_export_user"):           # wave 8: all my data, one file
            import json as _json
            data = _json.dumps(self.hub.sec.export(uid), ensure_ascii=False, indent=1, default=str).encode("utf-8")
            return await self.tg.send_document_bytes(chat, "my-data.json", data, caption="📦 כל המידע שלך שנשמר בבוט")
        if cmd == "/terms" and features.on("terms_privacy_pages"):
            base = self.s.public_url
            return await self._send(chat, "📜 תנאי השימוש ומדיניות הפרטיות" + (f":\n{base}/terms.html\n{base}/privacy.html" if base else " זמינים באפליקציה."))
        if cmd == "/start" and rest.startswith("applogin_"):
            return await self.app_login_ask(uid, chat, rest[len("applogin_"):])
        if cmd == "/start":
            who = getattr(self, "_from", {}) or {}
            await self.home.home(uid, chat, who.get("first_name", ""), keyboard=True)
            if self.hub.sec.needs_consent(uid):                         # terms_privacy_pages (wave 8): one tap, once
                base = self.s.public_url
                await self.tg.send_message(chat, "📜 השימוש בבוט כפוף לתנאי השימוש ולמדיניות הפרטיות" +
                                           (f":\n{base}/terms.html\n{base}/privacy.html" if base else "."),
                                           reply_markup={"inline_keyboard": [[{"text": "✅ קראתי ואני מסכים/ה", "callback_data": "sx:consent"}]]})
            if features.on("custom_welcome") and features.cfg("custom_welcome", "text"):
                await self.tg.send_message(chat, str(features.cfg("custom_welcome", "text")))
            elif features.on("branding") and self.hub.admin.branding().get("welcome"):       # branding (wave 7)
                await self.tg.send_message(chat, self.hub.admin.branding()["welcome"])
            if features.on("edit_all_texts") and self.hub.admin.text("welcome_extra"):
                await self.tg.send_message(chat, self.hub.admin.text("welcome_extra"))
            return
        if cmd == "/about":
            return await self._send(chat, credits_text(APP_VERSION))
        if cmd == "/help":
            return await self.home.help(uid, chat, rest.strip() or "home")
        if cmd in ("/clean", "/clear"):
            n = await self.home.clean(chat)
            return await self.hub.cards.screen(chat, f"🧹 נוקו {n} הודעות. הקבצים והתוצאות נשארו." if n else
                                               "🧹 הצ'אט כבר נקי.", [[{"text": "🏠 מסך הבית", "callback_data": "hm:home"}]])
        if cmd == "/home":
            return await self.home.home(uid, chat)
        if cmd == "/reset":
            self.hub.reset_history(uid)
            return await self._send(chat, "🧹 ההקשר נוקה: שיחה חדשה, ה-AI לא זוכר את ההודעות הקודמות.")
        if cmd == "/search":
            found = filelib.search(self.hub.db, rest, 10)
            if not found:
                return await self._send(chat, "לא נמצאו קבצים. נסה מילות חיפוש אחרות.")
            return await self._send(chat, f"נמצאו {len(found)} תוצאות. לחץ כדי לקבל את הקובץ:",
                                    reply_markup=_kb_results(found))
        if cmd == "/ai":
            return await self.ai(uid, chat, rest) if rest else await self._send(chat, "כתוב: /ai השאלה שלך")
        if cmd in ("/movies", "/films", "/movie"):
            return await (self.movies_search(uid, chat, rest) if rest else self.movies_home(uid, chat))
        if cmd == "/model":
            return await self.model_menu(uid, chat)
        if cmd == "/apk":
            return await self.apk_ui.command(uid, chat, rest)
        if cmd == "/music":
            return await self.music_ui.home(uid, chat)
        if cmd == "/dlprefs":
            return await self.dl_ui.prefs_screen(uid, chat)
        if cmd == "/github":
            return await self.apk_ui.github_command(uid, chat, rest)

        if cmd in ("/dl", "/clip", "/video", "/jobs", "/cancel"):
            return await self.job_command(uid, chat, cmd, rest)

        if await self.hub.plugins.dispatch_command(cmd[1:], uid, chat, rest):
            return

        if not admin:
            return await self._send(chat, "פקודה לא מוכרת. /help")

        if await self.admin_command(uid, chat, cmd, rest):
            return

        sd = self.hub.selfdev
        if cmd == "/upgrade":
            return await sd.cmd_upgrade(uid, chat, rest)
        if cmd == "/addcode":
            name, _, code = rest.partition("\n")
            first = name.split(None, 1)
            if len(first) == 2 and not code:          # "/addcode name code on the same line"
                name, code = first
            code = re.sub(r"^```(?:python|py)?\s*\n|```\s*$", "", code.strip(), flags=re.M)
            return await sd.cmd_addcode(uid, chat, name.strip(), code)
        if cmd == "/versions":
            return await sd.cmd_versions(chat)
        if cmd == "/rollback":
            await sd.rollback(chat, rest)
            return
        if cmd == "/version":
            return await sd.cmd_version(chat)
        if cmd == "/check":
            return await sd.cmd_check(chat, quick=rest.strip().lower() == "quick")
        if cmd == "/selftest":
            return await self.selftest_ui.run(uid, chat)
        if cmd == "/musicstore":
            return await self.music_ui.store_command(uid, chat)
        if cmd in ("/moviestore", "/stores"):
            if cmd == "/stores":
                return await self.stores.screen(uid, chat)
            await self.stores.on_callback(uid, chat, "sc:help:mv")
            return

        if await self.remote_command(uid, chat, cmd, rest):
            return
        if cmd == "/providers":
            return await self._send(chat, self.render_providers())
        if cmd == "/addkey":
            return await self.addkey(chat, m_id=None, rest=rest)
        if cmd == "/addprovider":
            parts = rest.split()
            if len(parts) < 4:
                return await self._send(chat, "שימוש: /addprovider שם סוג כתובת מודל\nלדוגמה:\n"
                                        "/addprovider mylocal openai http://host:11434/v1 llama3")
            try:
                self.hub.router.add_provider(parts[0], parts[1], parts[2], parts[3])
                return await self._send(chat, f"✅ הספק {parts[0]} נוצר. עכשיו: /addkey {parts[0]} המפתח")
            except ValueError as e:
                return await self._send(chat, f"❌ {e}")
        if cmd == "/setmodel":
            parts = rest.split()
            row = self.hub.db.one("SELECT id FROM providers WHERE name=?", (parts[0],)) if len(parts) == 2 else None
            if not row:
                return await self._send(chat, "שימוש: /setmodel שם-ספק מודל")
            self.hub.router.update_provider(row["id"], model=parts[1])
            return await self._send(chat, "✅ המודל עודכן.")
        if cmd == "/automodel":
            if rest.lower() in ("on", "off", "כן", "לא"):
                self.hub.router.set_auto_upgrade(rest.lower() in ("on", "כן"))
            on = self.hub.router.auto_upgrade_on()
            return await self._send(chat, ("✅ פעיל: כשיוצאת גרסה חדשה של מודל (למשל Gemini 3.8 → 3.9) הבוט עובר אליה לבד "
                                           "ומודיע לך, עם כפתור להחזרה." if on else
                                           "⏸ כבוי: הבוט לא עובר לגרסאות חדשות לבד. מודל שהוצא משימוש עדיין מוחלף אוטומטית.")
                                    + "\nלשינוי: /automodel on או /automodel off")
        if cmd == "/refreshmodels":
            await self._send(chat, "🔄 בודק מה כל ספק מציע עכשיו…")
            ch = await self.hub.router.refresh_models()
            return await self._send(chat, "✅ הכול מעודכן, לא היה צורך בשינוי." if not ch else
                                    "✅ עודכנו: " + ", ".join(f"{c['provider']}: {c['new']}" for c in ch))
        if cmd == "/settmdb":
            if not rest:
                return await self._send(chat, "שימוש: /settmdb המפתח\nמפתח חינמי: themoviedb.org ← הרשמה ← Settings ← API "
                                              "(מתאים גם 'API Key' וגם 'API Read Access Token'). ההודעה עם המפתח נמחקת.")
            try:
                self.hub.movies.set_tmdb_key(rest.split()[0])
                ok = await self.hub.movies.tmdb().check()
            except MovieError as e:
                return await self._send(chat, f"❌ {e}")
            except Exception as e:  # noqa: BLE001 - shown to the admin as-is
                return await self._send(chat, f"⚠️ המפתח נשמר, אבל הבדיקה מול TMDB נכשלה: {str(e)[:150]}")
            self.hub.jobs.start_catalog(uid, scan=False)
            return await self._send(chat, ("✅ מפתח TMDB נשמר (מוצפן) ונבדק. " if ok else "✅ נשמר. ") +
                                    "מוסיף עכשיו פוסטרים, תקצירים וז'אנרים לכל הסרטים. ההתקדמות בכרטיס שמתעדכן לבד.")
        if cmd == "/catalog":
            arg = rest.strip().lower()
            self.hub.jobs.start_catalog(uid, full=arg == "full", scan=arg != "quick")
            return                                   # the job's live card shows the progress
        if cmd == "/testai":
            return await self.testai(chat, rest)
        if cmd == "/update":
            return await self.update_ui.screen(chat)
        if cmd == "/coderepo":
            return await self.coderepo_ui.command(uid, chat, rest)
        if cmd == "/backup":
            return await self.backup(chat)
        return await self._send(chat, "פקודה לא מוכרת. /help")

    async def admin_command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        """Routing, usage, LiteLLM, Telegram-account and group-history commands. Returns True when handled."""
        router, db = self.hub.router, self.hub.db
        parts = rest.split()
        if cmd == "/admin":
            await self.admin.home(chat)
        elif cmd == "/slim":                                      # 2.40.5
            if parts and parts[0].lower() == "details" and len(parts) > 1 and parts[1].lower() in ("on", "off"):
                keep = parts[1].lower() == "on"                   # 2.41.0: captions / sizes of placed files kept or not
                n = await asyncio.to_thread(self.hub.placed.set_details, keep)
                await self._send(chat, "✅ הכיתובים והרזולוציה של קבצים שבמחסן נשמרים." if keep else
                                 f"✅ הכיתובים והרזולוציה של קבצים שבמחסן לא נשמרים יותר ({n:,} נמחקו עכשיו). סימוני 18+ והאיכות ננעלו.")
            elif parts and parts[0].lower() == "now":
                self.hub._spawn(self.hub.slim.now(chat))
            else:
                await self._send(chat, await asyncio.to_thread(self.hub.slim.report))
        elif cmd == "/feat":
            await self.admin.feat_command(uid, chat, rest)
        elif cmd == "/routing":
            if parts and parts[0] in MODES:
                router.set_mode(parts[0])
                await self._send(chat, f"✅ מצב ניתוב: {MODE_HE[parts[0]]}")
            else:
                await self.admin.a_routing(uid, chat, "")
        elif cmd == "/phone":
            if rest:
                await self.phone_start(chat, rest)
            else:
                await self.phone_ui.menu(chat)
        elif cmd == "/stop":
            await self.hub.phone.stop("עצירת חירום (/stop)")
            await self._send(chat, "🛑 עצרתי. לסוכן אין שליטה במכשיר.")
        elif cmd == "/phonelog":
            await self._send(chat, render_audit(self.hub.phone.audit(limit=int(parts[0]) if parts and parts[0].isdigit() else 40)))
        elif cmd == "/phonemode":
            if parts and parts[0] in ("all", "critical"):
                self.s.phone_mode = parts[0]
                await self._send(chat, f"✅ מצב אישור: {'כל פעולה' if parts[0] == 'all' else 'פעולות קריטיות'} (חל על הסשן הבא)")
            else:
                await self._send(chat, "שימוש: /phonemode all|critical")
        elif cmd == "/doctor":
            from .doctor import run_doctor
            await self._send(chat, await run_doctor(self.s, self.tg, online=True))
        elif cmd == "/usage":
            await self.admin.a_usage(uid, chat, "")
        elif cmd == "/setvision":
            row = db.one("SELECT id FROM providers WHERE name=?", (parts[0],)) if parts else None
            if not row or len(parts) < 2 or parts[1].lower() not in ("on", "off", "כן", "לא"):
                await self._send(chat, "שימוש: /setvision ספק on|off\n(מסמן אם המודל של הספק מקבל תמונות. נדרש לשליטה בטלפון)")
            else:
                router.update_provider(row["id"], vision=1 if parts[1].lower() in ("on", "כן") else 0)
                await self._send(chat, "✅ עודכן.")
        elif cmd in ("/setprice", "/setlimit", "/settier"):
            row = db.one("SELECT id FROM providers WHERE name=?", (parts[0],)) if parts else None
            try:
                if not row:
                    raise ValueError("שימוש: " + {"/setprice": "/setprice ספק מחיר_קלט מחיר_פלט (דולר למיליון טוקנים)",
                                                  "/setlimit": "/setlimit ספק טוקנים_ליום (0 = ללא הגבלה)",
                                                  "/settier": "/settier ספק fast|balanced|strong (או מהיר|מאוזן|חזק)"}[cmd])
                if cmd == "/setprice":
                    router.update_provider(row["id"], price_in=float(parts[1]), price_out=float(parts[2]))
                elif cmd == "/setlimit":
                    router.update_provider(row["id"], daily_limit=int(parts[1]))
                else:
                    router.update_provider(row["id"], tier=TIER_WORDS.get(parts[1].lower(), parts[1].lower()))
                await self._send(chat, "✅ עודכן.")
            except (ValueError, IndexError) as e:
                await self._send(chat, f"❌ {e}")
        elif cmd == "/addlitellm":
            await self.addlitellm(chat, parts)
        elif cmd == "/tguser":
            st = await self.hub.tguser.status() if self.hub.tguser.configured() else {
                "connected": False, "error": "עדיין לא הוגדר סשן. ראה TGUSER_HE.md"}
            await self._send(chat, (f"🔗 מחובר לחשבון: {st['name']} @{st['username']}" if st["connected"]
                                    else f"❌ לא מחובר: {st['error']}"),
                             reply_markup={"inline_keyboard": [[{"text": "👥 קבוצות טלגרם", "callback_data": "ad:groups"}]]})
        elif cmd == "/setsession":
            try:
                self.hub.tguser.set_session(rest)
                st = await self.hub.tguser.status()
                await self._send(chat, "✅ הסשן נשמר (מוצפן). " + (f"מחובר כ-{st['name']}." if st["connected"] else f"אבל: {st['error']}"))
            except TgUserError as e:
                await self._send(chat, f"❌ {e}")
        elif cmd == "/groups":
            await self.admin.a_groups(uid, chat, "")
        elif cmd == "/grouplinks":                                    # 2.47.0: a link to every scanned group / channel
            await self.hub.grouplinks.send(chat)
        elif cmd == "/groups_roles" or cmd == "/roles":                # 2.51.4: what every group is, and changing it
            await self.hub.roles.show(uid, chat)
        elif cmd == "/botlinks":                                      # 2.51.0: the groups the bot is admin / member of
            await self.hub.botlinks.send(chat, fresh=rest.strip().lower() == "fresh")
        elif cmd == "/crew":                                          # 2.49.0: helper bots and the whole rebuild
            await self.hub.crew.show(chat)
        elif cmd == "/sources":                                       # content_sources
            await self.admin.a_srcq(uid, chat, rest)
        elif cmd == "/new":                                           # 2.30.0: the recent ideas, one tap each
            await self.admin.a_new(uid, chat, "")
        elif cmd == "/syncgroup":
            if not parts:
                await self._send(chat, "שימוש: /syncgroup מזהה | @שם_משתמש | קישור\nאו לחץ על 👥 קבוצות טלגרם במסך הניהול.")
            else:
                try:
                    job = self.hub.jobs.start_sync(uid, rest)
                    if job.card and job.active:      # already running: its card moves down to the bottom
                        await self.hub.jobs.bump(job)
                except JobError as e:
                    await self.home.error(uid, chat, str(e))
        elif cmd == "/groupstats":
            if parts and parts[0].lstrip("-").isdigit():
                await self.admin.a_gstats(uid, chat, parts[0])
            else:
                await self.admin.a_groups(uid, chat, "")
        elif cmd == "/groupexport":
            if not parts or not parts[0].lstrip("-").isdigit():
                await self._send(chat, "שימוש: /groupexport מזהה_קבוצה [csv|json]")
            else:
                name, data = tgstore.export(db, int(parts[0]), parts[1] if len(parts) > 1 else "json")
                await self.tg.send_document_bytes(chat, name, data, "ייצוא היסטוריית הקבוצה")
        elif cmd == "/forgetgroup":
            n = tgstore.forget(db, int(parts[0])) if parts and parts[0].lstrip("-").isdigit() else None
            await self._send(chat, f"🗑 נמחקו {n:,} הודעות." if n is not None else "שימוש: /forgetgroup מזהה_קבוצה")
        else:
            return False
        return True

    async def remote_command(self, uid: int, chat: int, cmd: str, rest: str) -> bool:
        """Server-side chores, done from the chat. Returns True when handled."""
        r = self.remote
        parts = rest.split()
        if cmd == "/login":
            await r.login_start(uid, chat)
        elif cmd == "/logout":
            await r.on_login_callback(uid, chat, "lg:out")
        elif cmd == "/setapi":
            try:
                if len(parts) != 2:
                    raise TgUserError("שימוש: /setapi api_id api_hash (מ-my.telegram.org)")
                r.set_api(parts[0], parts[1])
                await self._send(chat, "✅ נשמר (מוצפן). עכשיו: /login")
            except TgUserError as e:
                await self._send(chat, f"❌ {e}")
        elif cmd == "/settings":
            text, kb = r.settings_screen()
            await self._send(chat, text, reply_markup=kb)
        elif cmd == "/set":
            try:
                if len(parts) < 2:
                    raise ValueError("שימוש: /set שם ערך   (רשימה: /settings)")
                val = r.apply_setting(parts[0], rest.split(None, 1)[1])
                await self._send(chat, f"✅ {parts[0]} = {val}")
            except ValueError as e:
                await self._send(chat, f"❌ {e}")
        elif cmd == "/users":
            await self._send(chat, r.users_text())
        elif cmd in ("/allow", "/disallow"):
            if not parts or not parts[0].lstrip("-").isdigit():
                await self._send(chat, f"שימוש: {cmd} מזהה_משתמש (מספר). מזהה אפשר לקבל מבקשת הגישה, או מהבוט @userinfobot.")
            elif cmd == "/allow":
                r.allow(int(parts[0]))
                await self._send(chat, "✅ נוסף לרשימת המורשים.")
            else:
                await self._send(chat, r.disallow(int(parts[0])))
        elif cmd == "/autosync":
            await self._send(chat, r.autosync(parts[0].lower() if parts else "", " ".join(parts[1:])))
        elif cmd == "/logs":
            await self._send(chat, r.logs_text(int(parts[0]) if parts and parts[0].isdigit() else 40) or "—")
        elif cmd == "/diag":
            await r.send_diag(chat)
        elif cmd == "/restart":
            await self._send(chat, "⚠️ להפעיל מחדש את הבוט? זה לוקח כמה שניות.",
                             reply_markup={"inline_keyboard": [[{"text": "✅ כן, הפעל מחדש", "callback_data": "ad:restartyes"},
                                                                {"text": "❌ ביטול", "callback_data": "ad:home"}]]})
        else:
            return False
        return True

    async def phone_start(self, chat: int, goal: str) -> None:
        try:
            sid = await self.hub.phone.start(goal, chat)
        except PhoneError as e:
            return await self._send(chat, f"❌ {e}")
        await self._send(chat, f"📱 התחלתי משימה #{sid}: {goal}\nאשלח לך צילום מסך והסבר לפני כל פעולה, ושום דבר לא יבוצע בלי אישור.\n"
                               "לעצירת חירום בכל רגע: הכפתור 🛑 או /stop")

    async def addlitellm(self, chat: int, parts: list[str]) -> None:
        """/addlitellm <url> <key> [model]  - connect a LiteLLM gateway (or any OpenAI-compatible proxy)."""
        if len(parts) < 2:
            return await self._send(chat, "שימוש: /addlitellm כתובת מפתח [מודל]\nלדוגמה:\n"
                                          "/addlitellm https://my-litellm.up.railway.app sk-xxxx gpt-4o-mini")
        url, key = parts[0].rstrip("/"), parts[1]
        model = parts[2] if len(parts) > 2 else ""
        if not url.startswith(("http://", "https://")):
            return await self._send(chat, "❌ הכתובת חייבת להתחיל ב-https://")
        if not url.endswith("/v1"):
            url += "/v1"
        router, db = self.hub.router, self.hub.db
        try:
            row = db.one("SELECT id FROM providers WHERE name='litellm'")
            if row:
                pid = row["id"]
                router.update_provider(pid, base_url=url, **({"model": model} if model else {}))
            else:
                pid = router.add_provider("litellm", "openai", url, model or "auto", 5)
            router.add_key(pid, key, "litellm")
        except ValueError as e:
            return await self._send(chat, f"❌ {e}")
        if model:
            return await self._send(chat, f"✅ השער חובר (מודל: {model}). בדיקה: /testai litellm")
        try:
            models = [m for m in await router.list_models(pid)
                      if not re.search(r"embed|whisper|tts|dall|image|moderation|rerank|audio|transcri", m, re.I)]
        except Exception as e:  # noqa: BLE001
            return await self._send(chat, f"⚠️ השער נשמר, אבל לא הצלחתי לקבל את רשימת המודלים ({e}).\n"
                                          "קבע מודל עם /setmodel litellm שם_המודל")
        if not models:
            return await self._send(chat, "⚠️ השער לא החזיר מודלים. הוסף מודל בממשק של LiteLLM, ואז /setmodel litellm שם")
        router.update_provider(pid, model=models[0], vision=1 if re.search(
            r"gpt-4o|gpt-[5-9]|gemini|claude|vision|-vl|llava|pixtral", models[0], re.I) else 0)
        await self._send(chat, f"✅ השער חובר. בחרתי את המודל {models[0]}.\nמודלים זמינים: " + ", ".join(models[:15]) +
                               "\nלהחלפה: /setmodel litellm שם_מודל")

    async def job_command(self, uid: int, chat: int, cmd: str, rest: str) -> None:
        jobs = self.hub.jobs
        try:
            if cmd == "/jobs":
                return await self.home.jobs(uid, chat)
            if cmd == "/cancel":
                ok = rest.strip().isdigit() and jobs.cancel(uid, int(rest))
                return await self._send(chat, "🛑 מבטל…" if ok else "לא נמצאה משימה פעילה עם המספר הזה.")
            if cmd == "/dl":
                parts = rest.split()
                if not parts:
                    return await self._send(chat, "שימוש: /dl קישור [mp3|m4a|opus] [360|480|720|1080|best]")
                args = parse_dl_args(parts[1:])
                if not args and features.on("link_ask"):              # 2.31.0: what the link really has, music links too
                    from .linkflow import kind_of
                    tok = self.links._keep(uid, parts[0], kind=kind_of(parts[0]))
                    return await self.links.on_callback(uid, chat, f"lk:y:{tok}", None)
                return await self.dl_ui.ask_or_start(uid, chat, parts[0], args)
            elif cmd == "/clip":
                parts = rest.split()
                if len(parts) != 3:
                    return await self._send(chat, "שימוש: /clip קישור התחלה סוף\nלדוגמה: /clip https://... 1:30 2:10")
                jobs.start_clip(uid, *parts)                   # bug_unused_job_var: its live card is the answer (like /video)
            else:  # /video
                lang = (re.search(r"-l\s+(\w+)", rest) or [None, "he"])[1]
                n = int((re.search(r"-n\s+(\d+)", rest) or [None, 6])[1])
                topic = re.sub(r"-[ln]\s+\w+", "", rest).strip()
                if not topic:
                    return await self._send(chat, "שימוש: /video הנושא שלך\nלדוגמה: /video 5 עובדות על החלל -n 5")
                jobs.start_video(uid, topic, lang, n)
        except (JobError, MediaError) as e:
            return await self.home.error(uid, chat, str(e))
        # the job's live card is the answer

    # ------------------------------------------------------------------ model picker
    async def model_menu(self, uid: int, chat: int, edit_id: int | None = None) -> None:
        r = self.hub.router
        admin = self.hub.is_admin(uid)
        cat = r.catalog(admin=admin, paid_for_all=self.s.paid_models_for_all)
        pref = self.hub.model_pref(uid)
        if not cat:
            return await self._send(chat, "🧠 עדיין אין מודלים זמינים." + (" הוסף מפתח: /addkey gemini המפתח" if admin else ""))
        cur = next((c for c in cat if pref and (c["provider_id"], c["model"]) == pref), None)
        now = f"{cur['label']} ({cur['provider_title']})" if cur else "✨ אוטומטי: הבוט בוחר לכל שאלה את המודל המתאים"
        lines = ["🧠 בחירת מודל", "", f"עכשיו: {now}", "",
                 "⚡ מהיר · ⚖️ מאוזן · 🧠 חזק · 💰 בתשלום (מחיר לכל מיליון טוקנים: קלט/פלט)"]
        if not admin and not self.s.paid_models_for_all:
            lines.append("מודלים בתשלום זמינים רק למנהל.")
        rows = [[{"text": ("✅ " if not cur else "") + "✨ אוטומטי (מומלץ)", "callback_data": "mdl:auto"}]]
        for i, c in enumerate(cat):
            mark = "✅ " if cur and (c["provider_id"], c["model"]) == (cur["provider_id"], cur["model"]) else ""
            price = f" · 💰${c['price'][0]:g}/${c['price'][1]:g}" if c["paid"] else (" · חינם" if c["free"] else "")
            data = f"mdl:{c['provider_id']}:{c['model']}"
            if len(data.encode()) > 64:
                data = f"mdl:{c['provider_id']}:#{i}"
            rows.append([{"text": f"{mark}{TIER_ICON.get(c['tier'], '')} {c['label']}{price}"[:64], "callback_data": data}])
        text = "\n".join(lines)
        if edit_id:
            try:
                await self.tg.call("editMessageText", chat_id=chat, message_id=edit_id, text=text,
                                   reply_markup={"inline_keyboard": rows})
                return
            except TGError:
                pass
        await self._send(chat, text, reply_markup={"inline_keyboard": rows})

    async def model_pick(self, uid: int, chat: int, arg: str, msg_id: int | None) -> str:
        r = self.hub.router
        if arg == "auto":
            r.set_pref(uid, None)
            await self.model_menu(uid, chat, msg_id)
            return "אוטומטי"
        pid, _, model = arg.partition(":")
        cat = r.catalog(admin=self.hub.is_admin(uid), paid_for_all=self.s.paid_models_for_all)
        if model.startswith("#") and model[1:].isdigit() and int(model[1:]) < len(cat):
            model = cat[int(model[1:])]["model"]
        ok = next((c for c in cat if str(c["provider_id"]) == pid and c["model"] == model), None)
        if not ok:
            return "המודל לא זמין לך"
        r.set_pref(uid, ok["provider_id"], ok["model"])
        await self.model_menu(uid, chat, msg_id)
        return f"נבחר: {ok['label']}"

    # ------------------------------------------------------------------ movies
    def _movies_kb_head(self, admin: bool) -> list:
        rows = []
        if self.s.public_url:
            rows.append([{"text": "🎬 פתח את אפליקציית הסרטים", "web_app": {"url": self.s.public_url + "/movies.html"}}])
        rows.append([{"text": "🔎 חיפוש סרט או סדרה", "callback_data": "mvl:search"},
                     {"text": "🆕 נוספו לאחרונה", "callback_data": "mvl:recent"}])
        rows.append([{"text": "🎭 ז'אנרים", "callback_data": "mvg:0"}])            # 2.39.0: every genre, with pages
        if admin:
            rows.append([{"text": "🛠 עדכון הקטלוג", "callback_data": "ad:cat"}])
        return rows

    def _movies_text(self, st: dict | None, g: list | None, admin: bool, loading: bool) -> str:
        if st is None:                 # 2.38.1: "טוען" only while it may still come; then the screen without the numbers
            return ("🎬 הסרטים שלי\n\n" + ("⏳ טוען את מספר הסרטים והסדרות…\n\n" if loading else "")
                    + "כתוב /movies ושם הסרט לחיפוש מהיר.")
        if not st["titles"]:
            text = "🎬 הקטלוג עדיין ריק."
            if admin:
                text += ("\n\nהקטלוג נבנה מהקבוצות שסרקת ומהקבצים ששלחת לבוט. לחץ על 🛠 עדכון הקטלוג "
                         "(או /catalog), ואם יש לך מפתח TMDB: /settmdb המפתח לפוסטרים וז'אנרים.")
            return text
        g = (g or [])[:6]
        return (f"🎬 הסרטים שלי\n\n{st['movies']:,} סרטים · {st['series']:,} סדרות · {st['groups']} מקורות"
                + ("\nז'אנרים מובילים: " + ", ".join(f"{x['name']} ({x['count']:,})" for x in g) if g else "")
                + ("\n⏳ מתעדכן…" if loading else "")
                + "\n\nכתוב /movies ושם הסרט לחיפוש מהיר.")

    async def movies_home(self, uid: int, chat: int) -> None:
        """2.36.0: answers at once (the numbers seen last, or "טוען"), and the numbers are worked out in the background:
        the message is updated every 5 seconds until they are ready, and for a minute after (a catalog being built)."""
        from .cards import Frame
        mv = self.hub.movies
        admin = self.hub.is_admin(uid)
        rows = self._movies_kb_head(admin)
        known = mv.stats_known()
        g_known = self.__dict__.setdefault("_mv_genres", {}).get(uid)
        mid = await self._send(chat, self._movies_text(known, g_known, admin, True), reply_markup={"inline_keyboard": rows})
        if not mid:
            return
        state = {"task": asyncio.create_task(mv.stats_fresh()), "rounds": 0, "st": known, "g": g_known}

        async def render():
            t = state["task"]
            state["rounds"] += 1
            if t.done():
                try:
                    state["st"], state["g"] = t.result()
                    self._mv_genres[uid] = state["g"]
                except Exception as e:  # noqa: BLE001 - the numbers are a bonus; the buttons work anyway
                    log.warning("movies stats: %s", e)
                done = state["rounds"] >= 12 or state["st"] is None       # about a minute of live numbers
                if not done:
                    state["task"] = asyncio.create_task(mv.stats_fresh())
                return Frame(self._movies_text(state["st"], state["g"], admin, False), rows, done)
            # 2.38.1: no numbers after 10 seconds -> the screen without them (they come by the next open), never "טוען" for good
            late = state["rounds"] >= 2 and state["st"] is None
            if late:
                log.info("movies stats: not ready after 10 s, shown without the numbers")
            return Frame(self._movies_text(state["st"], state["g"], admin, not late), rows, late or state["rounds"] >= 60)

        self.hub.cards.live(chat, mid, render, key=f"movies:{chat}", every=5, title="🎬 הסרטים שלי")
        state["task"].add_done_callback(lambda _t: self.hub.cards.poke(f"movies:{chat}"))   # the numbers as soon as ready

    async def movies_search(self, uid: int, chat: int, q: str) -> None:
        self.__dict__.setdefault("_last_q", {})[uid] = q
        found = self.hub.movies.search(q, 10)
        sxn = self.hub.seasons
        partial = sxn.matches(q, uid) if sxn.on() else []          # 2.43.0: hidden until whole - shown with the reason
        if partial and not found:
            return await self._send(chat, sxn.card_text(partial[0]["id"]), reply_markup=sxn.card_keyboard(partial[0]["id"], uid))
        if partial:
            kb = _kb_movies(found)
            kb["inline_keyboard"] += [[{"text": f"📺 {p['title'][:34]}" + (f" ({p['year']})" if p["year"] else "") + " · ❌ חסרים פרקים",
                                        "callback_data": f"sx:card:{p['id']}"}] for p in partial[:3]]
            self.hub.admin.log_search(uid, q, len(found), "bot")
            return await self._send(chat, f"🔎 {len(found)} תוצאות עבור \"{q}\". בחר:", reply_markup=kb)
        sx = self.hub.movies.searchx
        if not found and features.on("translit_search"):          # wave 6: the AI's guess for a Hebrew spelling
            guess = await sx.ai_translit(self.hub.router, q)
            if guess:
                found = self.hub.movies.search(guess, 10)
        if not found:
            rows = []
            dym = sx.did_you_mean(q) if features.on("did_you_mean") else ""
            if dym:
                rows.append([{"text": f"🔎 {dym}", "callback_data": f"mvl:q:{dym}"[:64]}])
            if self.hub.is_admin(uid) and features.on("ondemand_search") and self.hub.tguser.configured():
                rows.append([{"text": "📡 לחפש בכל הקבוצות שלי", "callback_data": self.gx2.search_token(uid, q)}])
                if not dym and not features.on("search_alert"):                       # 2.32.0: the button needs a message
                    return await self._send(chat, f"🔎 לא מצאתי \"{q}\" בקטלוג.", reply_markup={"inline_keyboard": rows})
            if features.on("search_alert"):
                sx.alert(uid, q)
                return await self._send(chat, f"🔎 לא מצאתי \"{q}\"." + (f" התכוונת ל{dym}?" if dym else "")
                                        + "\n🔔 אודיע לך כשמשהו כזה ייכנס לקטלוג.", **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))
            if dym:
                return await self._send(chat, f"🔎 לא מצאתי \"{q}\". התכוונת ל{dym}?", reply_markup={"inline_keyboard": rows})
            self.hub.admin.log_search(uid, q, 0, "bot")
            return await self._send(chat, self.hub.admin.text("movie_not_found", q=q))
        self.hub.admin.log_search(uid, q, len(found), "bot")
        await self._send(chat, f"🔎 {len(found)} תוצאות עבור \"{q}\". בחר:", reply_markup=_kb_movies(found))

    async def movie_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        mv = self.hub.movies
        kind, _, arg = data.partition(":")
        if kind == "mvs":                                         # send a file
            await self.tg.call("answerCallbackQuery", callback_query_id=cb_id, text="📥 שולח את הקובץ…")
            try:
                await self.tg.call("sendChatAction", chat_id=chat, action="upload_video")
            except TGError:
                pass
            try:
                await mv.send(int(arg), uid)
            except MovieError as e:
                await self._send(chat, f"❌ {e}")
                return
            await self.mv_extra.after_send(uid, chat, int(arg))
            return
        if cb_id:
            await self.tg.call("answerCallbackQuery", callback_query_id=cb_id)
        if kind == "mvl":
            if arg.startswith("q:"):                              # "did you mean": search the suggested name
                return await self.movies_search(uid, chat, arg[2:])
            if arg == "home":
                return await self.movies_home(uid, chat)
            if arg == "search":
                self.pending[uid] = "movies"
                return await self._send(chat, "🔎 איזה סרט או סדרה לחפש? כתוב שם (בעברית או באנגלית).")
            items = mv.browse(sort="new", limit=10)["items"]
            return await self._send(chat, "🆕 נוספו לאחרונה:", reply_markup=_kb_movies(items))
        if kind == "mvss":                                        # episodes of one season
            mid, _, season = arg.partition(":")
            it = mv.item(int(mid))
            if not it:
                return
            eps = [x for x in it["sources"] if str(x["season"]) == season][:40]
            rows = [[{"text": f"📥 {x['label']}" + (f" · {x['quality']}" if x["quality"] else "") +
                      (f" · {x['size']}" if x["size"] else ""), "callback_data": f"mvs:{x['id']}"}] for x in eps]
            return await self._send(chat, f"📺 {it['title']} · עונה {season}", reply_markup={"inline_keyboard": rows})
        sxn = self.hub.seasons
        if kind == "mv" and arg.isdigit() and sxn.on() and int(arg) in sxn.hidden_for(uid):   # 2.43.0
            return await self._send(chat, sxn.card_text(int(arg)), reply_markup=sxn.card_keyboard(int(arg), uid))
        it = self.hub.account.sort_sources(uid, mv.item(int(arg)))      # content_lang_pref
        if not it:
            return await self._send(chat, "הכותר לא נמצא.")
        head = f"{'📺' if it['type'] == 'series' else '🎬'} {it['title']}" + (f" ({it['year']})" if it["year"] else "")
        meta = " · ".join(x for x in ((f"⭐ {it['rating']:.1f}" if it["rating"] else ""), ", ".join(it["genres"][:3])) if x)
        body = (it["overview"] or "")[:700]
        text = "\n".join(x for x in (head, it["title_en"] if it["title_en"] and it["title_en"] != it["title"] else "", meta,
                                      "", body) if x is not None).strip()
        st = sxn.status(it["id"]) if it["type"] == "series" else None    # 2.43.0: every season, how many of how many
        if st and st["seasons"]:
            lines = sxn.season_lines(st, limit=8)
            text = text[:1020 - sum(len(x) + 1 for x in lines) - 2] + "\n\n" + "\n".join(lines)
        if it["type"] == "series" and len(it["sources"]) > 8 and it["seasons"]:
            rows = [[{"text": f"📂 עונה {n} ({sum(1 for x in it['sources'] if x['season'] == n)} פרקים)",
                      "callback_data": f"mvss:{it['id']}:{n}"}] for n in it["seasons"][:20]]
        else:
            rows = [[{"text": f"📥 {x['label']}" + (f" · {x['quality']}" if x["quality"] else "") +
                      (f" · {x['size']}" if x["size"] else ""), "callback_data": f"mvs:{x['id']}"}] for x in it["sources"][:10]]
        kb = {"inline_keyboard": rows + self.mv_extra.item_rows(uid, it) + self.axb.title_row(it)
                                + self.mv_extra.rename_row(uid, it)}
        if it["poster"]:
            try:
                await self.tg.call("sendPhoto", chat_id=chat, photo=it["poster"].replace("/w342/", "/w500/"),
                                   caption=text[:1020], reply_markup=kb)
                return
            except TGError:
                pass
        await self._send(chat, text or it["title"], reply_markup=kb)

    # ------------------------------------------------------------------ 2.43.0: series with a missing episode
    async def series_callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        sxn = self.hub.seasons
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        mid = int(p[2]) if len(p) > 2 and p[2].lstrip("-").isdigit() else 0
        ans = lambda t="": self.tg.call("answerCallbackQuery", callback_query_id=cb_id, **({"text": t} if t else {}))  # noqa: E731
        if act == "card":
            await ans()
            return await self._send(chat, sxn.card_text(mid), reply_markup=sxn.card_keyboard(mid, uid))
        if act == "show":
            sxn.reveal(uid, mid)
            await ans("👁 מוצגת לך")
            return await self.movie_callback(uid, chat, f"mv:{mid}", "")
        if act == "chk":
            await self.hub.movies.personal.extra(mid, force=True)
            sxn.refresh([mid])
            st = sxn.status(mid) or {}
            if st.get("state") != "missing":
                await ans("✅ הסדרה מלאה עכשיו")
                return await self.movie_callback(uid, chat, f"mv:{mid}", "")
            await ans("עדיין חסרים פרקים")
            return await self._send(chat, sxn.card_text(mid), reply_markup=sxn.card_keyboard(mid, uid))
        if act == "more":
            await ans()
            q = self.__dict__.get("_last_q", {}).get(uid) or (self.hub.db.one("SELECT title FROM movies WHERE id=?", (mid,)) or {"title": ""})["title"]
            found = self.hub.movies.search(q, 10)
            others = [x for x in sxn.matches(q, uid, 8) if x["id"] != mid]
            kb = _kb_movies(found)
            kb["inline_keyboard"] += [[{"text": f"📺 {x['title'][:34]} · ❌ חסרים פרקים", "callback_data": f"sx:card:{x['id']}"}]
                                      for x in others[:4]]
            if not kb["inline_keyboard"]:
                return await self._send(chat, f"🔎 אין תוצאות נוספות עבור \"{q}\".")
            return await self._send(chat, f"🔎 עוד תוצאות עבור \"{q}\":", reply_markup=kb)
        if act in ("all", "hide") and self.hub.is_admin(uid):
            sxn.force(mid, uid, show=act == "all")
            await ans("🌍 מוצגת לכולם" if act == "all" else "🙈 מוסתרת שוב עד שתהיה מלאה")
            if msg_id and len(p) > 3 and p[3] == "adm":
                return await self.series_admin_card(chat, mid)
            return await self.movie_callback(uid, chat, f"mv:{mid}", "") if act == "all" else None
        if act == "adm" and self.hub.is_admin(uid):
            await ans()
            return await self.series_admin_card(chat, mid)
        if act == "pg" and self.hub.is_admin(uid):
            await ans()
            return await self.series_admin(chat, mid)
        await ans()

    async def series_admin(self, chat: int, page: int) -> None:
        sxn = self.hub.seasons
        rows, n = sxn.admin_list(page)
        if not n:
            return await self._send(chat, "📺 אין סדרות שחסרים בהן פרקים ✨")
        state = "מוסתרות עד שיהיו מלאות" if sxn.on() else "מוצגות (המתג כבוי)"
        kb = [[{"text": ("🌍 " if r["forced"] else "❌ ") + f"{r['title'][:30]}" + (f" ({r['year']})" if r["year"] else "")
                + f" · חסרים {r['need'] - r['have']}", "callback_data": f"sx:adm:{r['movie_id']}"}] for r in rows]
        nav = []
        if page > 0:
            nav.append({"text": "➡️ הקודם", "callback_data": f"sx:pg:{page - 1}"})
        if (page + 1) * 10 < n:
            nav.append({"text": "הבא ⬅️", "callback_data": f"sx:pg:{page + 1}"})
        if nav:
            kb.append(nav)
        await self._send(chat, f"📺 סדרות שחסרים בהן פרקים: {n:,}\n{state}. 🌍 = מוצגת לכולם בכל זאת.",
                         reply_markup={"inline_keyboard": kb})

    async def series_admin_card(self, chat: int, mid: int) -> None:
        sxn = self.hub.seasons
        st = sxn.status(mid) or {"seasons": [], "forced": False}
        m = self.hub.db.one("SELECT title, year FROM movies WHERE id=?", (mid,))
        head = f"📺 {m['title']}" + (f" ({m['year']})" if m and m["year"] else "") if m else "📺"
        kb = [[{"text": "🙈 להסתיר עד שתהיה מלאה" if st["forced"] else "🌍 להציג לכולם",
                "callback_data": f"sx:{'hide' if st['forced'] else 'all'}:{mid}:adm"}],
              [{"text": "🔄 לבדוק שוב", "callback_data": f"sx:chk:{mid}"}],
              [{"text": "⬅️ לרשימה", "callback_data": "sx:pg:0"}]]
        await self._send(chat, head + "\n\n" + "\n".join(sxn.season_lines(st, 20)), reply_markup={"inline_keyboard": kb})

    async def menu(self, uid: int, chat: int) -> None:
        await self.home.more(uid, chat)              # one menu: "⋯ עוד"

    async def menu_action(self, uid: int, chat: int, action: str) -> None:
        if action == "search":
            return await self._send(chat, "כתוב: /search מילות חיפוש")
        if action == "video":
            return await self._send(chat, "כתוב: /video הנושא שלך")
        if action == "jobs":
            return await self.job_command(uid, chat, "/jobs", "")
        if action == "movies":
            return await self.movies_home(uid, chat)
        if action == "model":
            return await self.model_menu(uid, chat)
        return await self.command(uid, chat, "/help")

    async def _send(self, chat: int, text: str, **kw):
        """Answers to the user's own action are screens: the newest one replaces the previous one."""
        mk = kw.pop("reply_markup", None)
        if kw or (mk and "inline_keyboard" not in mk):        # the reply keyboard, parse modes: a plain message
            return await self.tg.send_message(chat, text, **kw, **({"reply_markup": mk} if mk else {}))
        return await self.hub.cards.screen(chat, text, mk["inline_keyboard"] if mk else None)

    # ------------------------------------------------------------------
    async def ai(self, uid: int, chat: int, text: str) -> None:
        ax = self.hub.aix
        try:                                              # ai_intent (wave 8): "the next episode of X", "play me X"
            it = await ax.intent(uid, text)
        except Exception:  # noqa: BLE001
            it = None
        if it:
            if it["kind"] == "episode":
                try:
                    await self.hub.movies.send(it["source_id"], uid)
                    return await self.tg.send_message(chat, f"▶️ {it['title']} · עונה {it['season']} פרק {it['episode']}")
                except Exception as e:  # noqa: BLE001
                    return await self.tg.send_message(chat, f"❌ {e}")
            if it["kind"] == "song":
                rows = [[{"text": f"🎵 חיפוש: {it['q'][:30]}", "web_app": {"url": f"{self.s.public_url}/music.html?q={urllib.parse.quote(it['q'])}"}}]] \
                    if self.s.public_url else None
                return await self.tg.send_message(chat, f"🎵 \"{it['q']}\"" + ("" if rows else " · פתחו את המוזיקה ב-/music"),
                                                  **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))
            if it["kind"] == "none":
                return await self.tg.send_message(chat, it["text"])
        try:
            await self.tg.call("sendChatAction", chat_id=chat, action="typing")
        except TGError:
            pass
        live = {"mid": None}

        async def on_delta(t):                            # ai_streaming_reply: the message grows while it is written
            try:
                if live["mid"] is None:
                    live["mid"] = await self.hub.cards.send(chat, t + " ▌", kind="ai", keep=True)
                else:
                    await self.hub.cards.edit(chat, live["mid"], t + " ▌", wait=False)
            except Exception:  # noqa: BLE001
                pass
        try:
            out = await self.hub.chat(uid, text, on_delta=on_delta if features.on("ai_streaming_reply") else None)
        except AILimit as e:
            return await self._send(chat, str(e))
        except RateLimited:
            return await self._send(chat, "⏳ יותר מדי הודעות בדקה האחרונה. נסה שוב עוד רגע.")
        except AllProvidersFailed as e:
            msg = "😕 כל מנועי ה-AI לא זמינים כרגע."
            if self.hub.is_admin(uid):
                seen, why = set(), []
                for a in e.attempts:
                    if a.get("provider") not in seen:
                        seen.add(a.get("provider"))
                        why.append(f"• {a.get('provider')}: {explain(a)}")
                msg += "\n" + "\n".join(why[:5]) + "\n\nבדיקה מלאה: /testai · מודלים: /providers"
            return await self._send(chat, msg)
        rows = _kb_results(out["files"])["inline_keyboard"] if out["files"] else []
        rows = _kb_movies(out.get("movies") or [])["inline_keyboard"] + rows
        reply = out["reply"]
        if out.get("fallback"):
            reply += f"\n\n(המודל שבחרת לא ענה, ענה {out['model']} במקומו)"
        rows = rows[:12]
        if features.on("ai_clear_memory"):               # wave 8: a new conversation in one tap
            rows.append([{"text": "🧹 שיחה חדשה", "callback_data": "hm:reset"}])
        if live["mid"] and await self.hub.cards.edit(chat, live["mid"], reply, rows or None, force=True):
            return
        await self.hub.cards.send(chat, reply, rows or None, kind="ai", keep=True)

    async def group_ai(self, m: dict) -> None:
        """ai_group_mode: a message in a group that mentions the bot (or answers it) gets an answer there."""
        text = (m.get("text") or "").strip()
        uid = (m.get("from") or {}).get("id")
        if not text or not uid:
            return
        me = (await self.hub.bot_username() or "").lower()
        rep = (m.get("reply_to_message") or {}).get("from") or {}
        mentioned = bool(me) and f"@{me}" in text.lower()
        if not mentioned and not (rep.get("is_bot") and (rep.get("username") or "").lower() == me):
            return
        if not self.hub.is_allowed(uid):
            return
        q = re.sub(rf"@{re.escape(me)}\b", "", text, flags=re.I).strip() if me else text
        if not q:
            return
        try:
            out = await self.hub.chat(uid, q)
            reply = out["reply"]
        except AILimit as e:
            reply = str(e)
        except (RateLimited, AllProvidersFailed):
            reply = "⏳ העוזר עמוס כרגע. נסו שוב עוד מעט."
        try:
            await self.tg.send_message(m["chat"]["id"], reply[:4000], reply_to_message_id=m["message_id"])
        except TGError:
            pass

    def render_providers(self) -> str:
        provs = self.hub.router.list_providers()
        if not provs:
            return "אין ספקים עדיין. הוסף עם:\n/addkey gemini המפתח-שלך\n\nספקים מוכנים: " + ", ".join(
                k for k in PRESETS if k != "custom")
        lines = []
        for p in provs:
            lines.append(f"{'🟢' if p['enabled'] else '⚪'} {p['name']} · {p['type']} · {p['model']} (עדיפות {p['priority']})")
            for k in p["keys"]:
                state = "✅" if k["enabled"] and not k["cooldown"] else ("⏸" if k["cooldown"] else "⚪")
                extra = f" · מנוחה {k['cooldown']}ש׳" if k["cooldown"] else ""
                lines.append(f"   {state} {k['hint']} {k['label']}{extra} · שימושים {k['uses']}")
        return "\n".join(lines)

    async def addkey(self, chat: int, m_id, rest: str) -> None:
        parts = rest.split()
        if len(parts) < 2:
            return await self._send(chat, "שימוש: /addkey ספק מפתח [שם]\nלדוגמה: /addkey groq gsk_xxx")
        name, key, label = parts[0].lower(), parts[1], " ".join(parts[2:])
        router = self.hub.router
        if PRESETS.get(name, {}).get("needs_account") and ":" not in key:      # 2.36.0: Cloudflare, the Account ID next
            uid = getattr(self, "_from", {}).get("id") or 0
            if uid:
                return await self.keypaste.handle(uid, chat, key, 0)
        try:
            row = self.hub.db.one("SELECT id FROM providers WHERE name=?", (name,))
            if row:
                router.add_key(row["id"], key, label)
            elif name in PRESETS and name != "custom":
                router.add_from_preset(name, key, label)
            else:
                return await self._send(chat, "ספק לא מוכר. ספקים מוכנים: " + ", ".join(
                    k for k in PRESETS if k != "custom") + "\nאו צור ספק חדש עם /addprovider")
        except ValueError as e:
            return await self._send(chat, f"❌ {e}")
        warn = key_problem(name, key) if name in PRESETS else ""
        await self._send(chat, f"✅ המפתח נוסף ל-{name} (ההודעה עם המפתח נמחקת מהצ'אט)." + (f"\n⚠️ {warn}" if warn else "")
                         + f"\nבדיקה: /testai {name}")

    async def testai(self, chat: int, name: str) -> None:
        provs = self.hub.router.list_providers()
        if name:
            provs = [p for p in provs if p["name"] == name]
        if not provs:
            return await self._send(chat, "לא נמצאו ספקים לבדיקה.")
        lines = []
        for p in provs:
            r = await self.hub.router.test_provider(p["id"])
            lines.append(f"{'✅' if r['ok'] else '❌'} {p['name']}: " +
                         (f"{r['model']} · {r['ms']}ms" + (f"\n   🔁 {r['note']}" if r.get("note") else "") if r["ok"] else r["error"]))
        await self._send(chat, "\n".join(lines))

    async def backup(self, chat: int) -> None:
        await self.send_backup(chat)

    async def send_backup(self, chat: int) -> bool:
        """2.38.0: the whole database, compressed, to this chat in Telegram (tgbackup.py) — in the background, with its
        progress in one message. Nothing is kept on the server. False when a backup is already being sent."""
        if self.hub.tgbackup.start(chat, "לפי בקשה"):
            return True
        await self._send(chat, "⏳ גיבוי כבר נשלח עכשיו. הוא יגיע בעוד רגע.")
        return False

    async def restore(self, chat: int, m: dict) -> None:
        media = filelib.extract_media(m)
        if not media:
            return await self._send(chat, "❌ קובץ גיבוי לא תקין.")
        if media["size"] > 15 * 1024 * 1024:            # 2.38.0: a big backup is restored on the server
            return await self._send(chat, "📦 הגיבוי גדול מכדי לשחזר דרך הבוט. משחזרים בשרת:\n"
                                          "1. מעלים את הקובץ (או את כל החלקים שלו) לתיקייה /root\n"
                                          "2. bash /root/tg-free-hub/deploy/restore.sh /root/<שם הקובץ>")
        data = await self.tg.download(media["file_id"])
        from .vault import decrypt_backup
        try:
            data = decrypt_backup(self.s.secret_key, data)        # 2.31.0: backups from 🗄 are encrypted
        except ValueError as e:
            return await self._send(chat, f"❌ {e}")
        if data[:2] == b"\x1f\x8b":                              # backup_compress: .db.gz
            import gzip
            data = gzip.decompress(data)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "restore.db")
            with open(path, "wb") as f:
                f.write(data)
            try:
                stats = self.hub.db.restore_from(path)
            except Exception as e:
                return await self._send(chat, f"❌ השחזור נכשל: {e}")
        await self.hub.selfdev.boot()
        await self._send(chat, f"✅ שוחזר: {stats['providers']} ספקים, {stats['keys']} מפתחות, {stats['files']} קבצים. "
                               f"גרסה פעילה: {self.hub.selfdev.active_label()}")
