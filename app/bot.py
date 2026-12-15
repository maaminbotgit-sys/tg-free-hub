import logging
import os
import re
import tempfile
import time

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
from .hub import Hub, RateLimited
from .jobs import JobError
from .media.common import MediaError
from .movies import MovieError
from .telegram import TGError
from .tguser.history import HistoryError
from . import features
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
        self.stores = StoresUI(hub, self)
        self.pending: dict[int, str] = {}      # what the next plain message means (search / video / download)
        self.remote = Remote(hub, self)

    async def handle(self, update: dict) -> None:
        cb = update.get("callback_query") or {}
        msg = update.get("message") or cb.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        cardlib.begin(chat, msg.get("message_id") if cb else None)
        try:
            if "callback_query" in update:
                await self.on_callback(update["callback_query"])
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
                await self.stores.on_my_chat_member(update["my_chat_member"])
            elif "message" in update:
                await self.on_message(update["message"])
        except TGError as e:
            log.warning("telegram error: %s", e)
        except USER_ERRORS as e:            # a refusal the user should read (limits, missing setup), never a "bug"
            if chat:
                uid = ((update.get("message") or {}).get("from") or cb.get("from") or {}).get("id", chat)
                await self.home.error(uid, chat, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("handler crashed")
            await self.hub.monitor.report(e, "טיפול בהודעה/כפתור")

    # ------------------------------------------------------------------
    async def on_callback(self, cb: dict) -> None:
        uid = cb["from"]["id"]
        data = cb.get("data", "")
        chat = (cb.get("message") or {}).get("chat", {}).get("id", uid)
        if features.on("maintenance_mode") and not self.hub.is_admin(uid):
            await self.tg.call("answerCallbackQuery", callback_query_id=cb["id"],
                               text=str(features.cfg("maintenance_mode", "text"))[:180], show_alert=True)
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

    async def on_message(self, m: dict) -> None:
        if m["chat"]["type"] != "private":
            return
        uid = m["from"]["id"]
        chat = m["chat"]["id"]
        text = (m.get("text") or "").strip()
        caption = (m.get("caption") or "").strip()

        if features.on("maintenance_mode") and not self.hub.is_admin(uid):
            await self.tg.send_message(chat, features.cfg("maintenance_mode", "text"))
            return
        if not self.hub.is_allowed(uid):
            await self.tg.send_message(chat, "⛔ אין לך הרשאה להשתמש בבוט הזה. שלחתי למנהל בקשה לאישור.")
            await self.remote.access_request(m)
            return

        if self.hub.is_admin(uid) and m.get("contact"):          # "send my number" button of /login
            return await self.remote.handle_contact(uid, chat, m["contact"])
        if self.hub.is_admin(uid) and text and self.pending.get(uid, "").startswith("login_") \
                and not text.startswith("/"):                   # api id/hash, phone, code or 2FA password: never left in the chat
            return await self.remote.handle_text(uid, chat, self.pending[uid], text, m["message_id"])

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

        if text in LABELS:
            self.pending.pop(uid, None)
            self.apk_ui.cancel(uid)
            if text in OLD_LABELS:                       # still the old long keyboard: the new one comes first
                await self.home.maybe_new_keyboard(uid, chat)
            await self.label_action(uid, chat, LABELS[text], m.get("from") or {})
            await self._tidy(chat, m)
            return
        if text.startswith("/"):
            self.pending.pop(uid, None)
            if text.lower().split()[0].split("@")[0] not in ("/apk", "/github"):
                self.apk_ui.cancel(uid)
            self._from = m.get("from") or {}
            await self.command(uid, chat, text)
            await self._tidy(chat, m)          # secrets first of all, but every command: the chat keeps only answers
            return
        if text and uid in self.pending:
            await self.pending_action(uid, chat, self.pending.pop(uid), text)
            await self._tidy(chat, m)
            return
        if text and await self.apk_ui.maybe_upgrade_by_name(uid, chat, text):   # "שדרג את X: ..."
            return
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

    async def pending_action(self, uid: int, chat: int, kind: str, text: str) -> None:
        if kind == "search":
            return await self.command(uid, chat, "/search " + text)
        if kind == "movies":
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
            await self._send(chat, f"🗑 נמחקו {n} הודעות.")
        else:
            await self._send(chat, "בוטל.")
    async def command(self, uid: int, chat: int, text: str) -> None:
        parts = text.split(None, 1)
        cmd = parts[0].split("@")[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        admin = self.hub.is_admin(uid)

        if cmd == "/menu":
            return await self.home.more(uid, chat)
        if cmd == "/history":
            return await self.history_screen(uid, chat, int(rest) if rest.isdigit() else 10)
        if cmd == "/forgetme":
            return await self.history_callback(uid, chat, "forget")
        if cmd == "/start" and rest.startswith("applogin_"):
            return await self.app_login_ask(uid, chat, rest[len("applogin_"):])
        if cmd == "/start":
            who = getattr(self, "_from", {}) or {}
            await self.home.home(uid, chat, who.get("first_name", ""), keyboard=True)
            if features.on("custom_welcome") and features.cfg("custom_welcome", "text"):
                await self.tg.send_message(chat, str(features.cfg("custom_welcome", "text")))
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
        elif cmd == "/groupsearch":
            res = tgstore.search_all(db, rest, 10) if rest else []
            await self._send(chat, "\n".join(f"[{r['title'] or r['chat_id']}] {r['date'][:10]} {r['sender_name'] or r['sender_id']}: "
                                              f"{r['text'][:160]}" for r in res) or "לא נמצאו הודעות. (/groupsearch מילים)")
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
                return await self.dl_ui.ask_or_start(uid, chat, parts[0], parse_dl_args(parts[1:]))
            elif cmd == "/clip":
                parts = rest.split()
                if len(parts) != 3:
                    return await self._send(chat, "שימוש: /clip קישור התחלה סוף\nלדוגמה: /clip https://... 1:30 2:10")
                job = jobs.start_clip(uid, *parts)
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
        if admin:
            rows.append([{"text": "🛠 עדכון הקטלוג", "callback_data": "ad:cat"}])
        return rows

    async def movies_home(self, uid: int, chat: int) -> None:
        mv = self.hub.movies
        st = mv.stats()
        admin = self.hub.is_admin(uid)
        if not st["titles"]:
            text = "🎬 הקטלוג עדיין ריק."
            if admin:
                text += ("\n\nהקטלוג נבנה מהקבוצות שסרקת ומהקבצים ששלחת לבוט. לחץ על 🛠 עדכון הקטלוג "
                         "(או /catalog), ואם יש לך מפתח TMDB: /settmdb המפתח לפוסטרים וז'אנרים.")
            return await self._send(chat, text, reply_markup={"inline_keyboard": self._movies_kb_head(admin)})
        g = mv.genre_counts()[:6]
        text = (f"🎬 הסרטים שלי\n\n{st['movies']:,} סרטים · {st['series']:,} סדרות · {st['groups']} מקורות"
                + ("\nז'אנרים מובילים: " + ", ".join(f"{x['name']} ({x['count']:,})" for x in g) if g else "")
                + "\n\nכתוב /movies ושם הסרט לחיפוש מהיר.")
        await self._send(chat, text, reply_markup={"inline_keyboard": self._movies_kb_head(admin)})

    async def movies_search(self, uid: int, chat: int, q: str) -> None:
        found = self.hub.movies.search(q, 10)
        if not found:
            return await self._send(chat, f"🔎 לא מצאתי סרט או סדרה בשם \"{q}\". נסה מילה אחרת, באנגלית או בעברית.")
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
        await self.tg.call("answerCallbackQuery", callback_query_id=cb_id)
        if kind == "mvl":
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
        it = mv.item(int(arg))
        if not it:
            return await self._send(chat, "הכותר לא נמצא.")
        head = f"{'📺' if it['type'] == 'series' else '🎬'} {it['title']}" + (f" ({it['year']})" if it["year"] else "")
        meta = " · ".join(x for x in ((f"⭐ {it['rating']:.1f}" if it["rating"] else ""), ", ".join(it["genres"][:3])) if x)
        body = (it["overview"] or "")[:700]
        text = "\n".join(x for x in (head, it["title_en"] if it["title_en"] and it["title_en"] != it["title"] else "", meta,
                                      "", body) if x is not None).strip()
        if it["type"] == "series" and len(it["sources"]) > 8 and it["seasons"]:
            rows = [[{"text": f"📂 עונה {n} ({sum(1 for x in it['sources'] if x['season'] == n)} פרקים)",
                      "callback_data": f"mvss:{it['id']}:{n}"}] for n in it["seasons"][:20]]
        else:
            rows = [[{"text": f"📥 {x['label']}" + (f" · {x['quality']}" if x["quality"] else "") +
                      (f" · {x['size']}" if x["size"] else ""), "callback_data": f"mvs:{x['id']}"}] for x in it["sources"][:10]]
        kb = {"inline_keyboard": rows}
        if it["poster"]:
            try:
                await self.tg.call("sendPhoto", chat_id=chat, photo=it["poster"].replace("/w342/", "/w500/"),
                                   caption=text[:1020], reply_markup=kb)
                return
            except TGError:
                pass
        await self._send(chat, text or it["title"], reply_markup=kb)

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
        try:
            await self.tg.call("sendChatAction", chat_id=chat, action="typing")
        except TGError:
            pass
        try:
            out = await self.hub.chat(uid, text)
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
        await self.hub.cards.send(chat, reply, rows[:12] if rows else None, kind="ai", keep=True)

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

    async def send_backup(self, chat: int) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hub-backup.db")
            self.hub.db.snapshot(path)
            with open(path, "rb") as f:
                data = f.read()
        name = time.strftime("hub-backup-%Y%m%d-%H%M.db")
        await self.tg.send_document_bytes(
            chat, name, data, "גיבוי. מפתחות ה-API מוצפנים ב-SECRET_KEY שלך. לשחזור: שלח אותי חזרה עם הכיתוב /restore")
        self.hub.db.dirty = False
        self.hub.db.meta_set("last_backup", str(time.time()))

    async def restore(self, chat: int, m: dict) -> None:
        media = filelib.extract_media(m)
        if not media or media["size"] > 15 * 1024 * 1024:
            return await self._send(chat, "❌ קובץ גיבוי לא תקין או גדול מדי.")
        data = await self.tg.download(media["file_id"])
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
