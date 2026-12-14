"""Music in the bot chat: /music (open the player, status), and setting up the storage channel.

The storage channel is a private Telegram channel where the bot keeps every song once. Adding the bot to a channel as
an admin is enough: the bot asks the admin whether to use it. Another way: /musicstore and forward any post from it."""
import logging

from ..telegram import TGError

log = logging.getLogger("music.ui")


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


YT_HE = {"all": "כל המשתמשים", "admins": "מנהלים בלבד", "off": "כבוי"}
STORE_HELP = (
    "📦 ערוץ מחסן לשירים\n\n"
    "כל שיר שנכנס לספרייה נשמר פעם אחת בערוץ פרטי בטלגרם, לא בשרת ולא בטלפון שלך.\n\n"
    "1. בטלגרם: עיפרון ← ערוץ חדש ← שם (למשל \"מחסן שירים\") ← סוג: פרטי.\n"
    "2. מנהלים ← הוספת מנהל ← חפשו את הבוט ← אשרו (צריך רק הרשאת פרסום).\n"
    "3. אשלח לכם כאן שאלה אם להשתמש בערוץ. לחצו כן, וזהו.\n\n"
    "אם הבוט כבר מנהל בערוץ: שלחו /musicstore והעבירו (Forward) לכאן הודעה כלשהי מהערוץ.\n"
    "טיפ: השתיקו את הערוץ ואל תיכנסו אליו, ככה שום שיר לא יורד לטלפון."
)


class MusicUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.m = hub.music
        self.offers: dict[int, str] = {}           # channel id -> title, waiting for the admin's yes
        self.waiting_forward: set[int] = set()

    async def say(self, chat: int, text: str, rows=None) -> None:
        await self.bot._send(chat, text, **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))

    def open_button(self) -> list:
        s = self.hub.s
        return [[{"text": "🎵 פתיחת המוזיקה", "web_app": {"url": s.public_url + "/music.html"}}]] if s.public_url else []

    async def home(self, uid: int, chat: int) -> None:
        a = self.m.access(uid)
        st = self.m.stats()
        lines = ["🎵 מוזיקה", "", f"בספרייה: {st['songs']:,} שירים ({st['size']}, שמורים בטלגרם, לא בשרת)."]
        if a["youtube"]:
            lines.append("שיר שעוד לא בספרייה מגיע מיוטיוב בהשמעה הראשונה (5 עד 15 שניות), ומאז הוא מיידי לכולם."
                         + (f"\nשירים חדשים היום: {a['used']} מתוך {a['quota']}." if a["quota"] else ""))
        else:
            lines.append("אפשר לנגן את השירים שכבר בספרייה.")
        lines.append("השירים מתנגנים בלי לרדת לטלפון. רק כפתור ההורדה שומר שיר אצלך.")
        rows = self.open_button()
        if a["admin"]:
            store = self.m.store()
            lines += ["", "ניהול:", f"• ערוץ מחסן: {store['title'] if store else 'עוד לא הוגדר ❗'}",
                      f"• שירים חדשים מיוטיוב: {YT_HE.get(a['mode'], a['mode'])}",
                      f"• מכסה יומית למשתמש: {self.hub.s.music_daily_quota or 'ללא הגבלה'}"]
            rows = rows + [[_b("📦 ערוץ המחסן", "mu:storehelp")],
                           [_b(f"🔁 מיוטיוב: {YT_HE.get(a['mode'], a['mode'])}", "mu:yt")],
                           [_b("➖ מכסה", "mu:q:-5"), _b("➕ מכסה", "mu:q:5")]]
        if not self.hub.s.public_url:
            lines.append("\n⚠️ אין כתובת ציבורית (PUBLIC_URL), אז נגן המוזיקה לא זמין במצב הזה.")
        await self.say(chat, "\n".join(lines), rows)

    # ------------------------------------------------------------------ storage channel
    async def on_my_chat_member(self, upd: dict) -> None:
        chat = upd.get("chat") or {}
        who = (upd.get("from") or {}).get("id")
        new = upd.get("new_chat_member") or {}
        if chat.get("type") != "channel":
            return
        store = self.m.store()
        if new.get("status") in ("left", "kicked") and store and store["id"] == chat.get("id"):
            self.m.clear_store()
            await self.hub.notify_admins(f"⚠️ הבוט הוסר מערוץ המחסן «{chat.get('title', '')}». שירים חדשים לא יישמרו "
                                         "עד שתגדירו ערוץ חדש (/music). שירים שכבר שמורים ממשיכים לעבוד.")
            return
        if new.get("status") != "administrator" or not who or not self.hub.is_admin(who):
            return
        if not new.get("can_post_messages", True):
            await self.say(who, f"הוספת אותי לערוץ «{chat.get('title', '')}», אבל בלי הרשאת פרסום. "
                                "כדי לשמור שם שירים צריך לתת לי \"פרסום הודעות\".")
            return
        await self.offer(who, chat["id"], chat.get("title", "ערוץ"))

    async def offer(self, uid: int, chat_id: int, title: str) -> None:
        self.offers[chat_id] = title
        cur = self.m.store()
        extra = f"\nהמחסן הנוכחי: «{cur['title']}». השירים שכבר שמורים שם ממשיכים לעבוד." if cur and cur["id"] != chat_id else ""
        await self.say(uid, f"📦 אני מנהל בערוץ «{title}». להשתמש בו כמחסן השירים?\n"
                            "השירים יישמרו שם בשקט (בלי התראות). הם לא יורדים לטלפון שלך אלא אם תיכנס לערוץ." + extra,
                       [[_b("✅ כן, זה המחסן", f"mu:store:{chat_id}"), _b("❌ לא", "mu:nostore")]])

    def wants_forward(self, uid: int, m: dict) -> bool:
        if uid not in self.waiting_forward:
            return False
        origin = m.get("forward_origin") or {}
        return origin.get("type") == "channel" or bool(m.get("forward_from_chat"))

    async def on_forward(self, uid: int, chat: int, m: dict) -> None:
        self.waiting_forward.discard(uid)
        ch = (m.get("forward_origin") or {}).get("chat") or m.get("forward_from_chat") or {}
        if ch.get("type") != "channel":
            return await self.say(chat, "זו לא הודעה מערוץ. שלחו /musicstore ונסו שוב.")
        try:
            me = await self.hub.tg.call("getMe")
            member = await self.hub.tg.call("getChatMember", chat_id=ch["id"], user_id=me["id"])
        except TGError:
            return await self.say(chat, "אני לא חבר בערוץ הזה. הוסיפו אותי כמנהל ונסו שוב.\n\n" + STORE_HELP)
        if member.get("status") != "administrator" or not member.get("can_post_messages", False):
            return await self.say(chat, "אני בערוץ, אבל לא מנהל עם הרשאת פרסום. תנו לי \"פרסום הודעות\" ונסו שוב.")
        await self.offer(uid, ch["id"], ch.get("title", "ערוץ"))

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "store" and len(parts) > 2:
            cid = int(parts[2])
            title = self.offers.pop(cid, "ערוץ")
            try:
                me = await self.hub.tg.call("getMe")
                member = await self.hub.tg.call("getChatMember", chat_id=cid, user_id=me["id"])
                if member.get("status") != "administrator":
                    raise TGError("getChatMember", "not admin")
            except TGError:
                await self.say(chat, "אני כבר לא מנהל בערוץ הזה. הוסיפו אותי שוב ונסו.")
                return "לא בוצע"
            self.m.set_store(cid, title)
            await self.say(chat, f"✅ «{title}» הוא עכשיו מחסן השירים. אפשר להתחיל לנגן.", self.open_button() or None)
            return "נשמר"
        if action == "nostore":
            await self.say(chat, "בסדר, לא שיניתי כלום.")
            return ""
        if action == "storehelp":
            self.waiting_forward.add(uid)
            await self.say(chat, STORE_HELP)
            return ""
        if action == "yt":
            opts = ("all", "admins", "off")
            cur = self.hub.s.music_youtube
            self.bot.remote.apply_setting("music_youtube", opts[(opts.index(cur) + 1) % 3] if cur in opts else "all")
            await self.home(uid, chat)
            return "עודכן"
        if action == "q" and len(parts) > 2:
            val = max(0, min(1000, int(self.hub.s.music_daily_quota or 0) + int(parts[2])))
            self.bot.remote.apply_setting("music_daily_quota", str(val))
            await self.home(uid, chat)
            return f"מכסה: {val or 'ללא הגבלה'}"
        return ""

    async def store_command(self, uid: int, chat: int) -> None:
        self.waiting_forward.add(uid)
        cur = self.m.store()
        await self.say(chat, (f"המחסן הנוכחי: «{cur['title']}».\n\n" if cur else "") + STORE_HELP)
