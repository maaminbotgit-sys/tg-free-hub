"""Storage channels: private Telegram channels where the bot keeps its own copy of the files.

🎬 movies: a copy of every movie the first time someone gets it (then it is sent from there, even if the group deletes
   the file). Videos the admin posts or forwards to the channel enter the catalog by themselves.
🎵 music: every song in the library is kept there once. Songs the admin posts or forwards there join the library.

Setting one up: add the bot to the channel as an admin (posting is enough). The bot asks which kind it is.
Another way: ⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן, then forward any post from the channel."""
import logging

from . import features
from .telegram import TGError

log = logging.getLogger("stores")

KIND_HE = {"mv": "🎬 מחסן הסרטים", "mu": "🎵 מחסן השירים"}
STEPS = ("1. בטלגרם: עיפרון ← ערוץ חדש ← שם (למשל \"{name}\") ← סוג: פרטי.\n"
         "2. מנהלים ← הוספת מנהל ← חפשו את הבוט ← אשרו (מספיקה הרשאת פרסום).\n"
         "3. אשאל כאן למה הערוץ ישמש. לחצו {button}, וזהו.\n\n"
         "הבוט כבר מנהל בערוץ? העבירו (Forward) לכאן הודעה כלשהי מהערוץ.\n"
         "טיפ: השתיקו את הערוץ. הקבצים לא יורדים לטלפון אלא אם נכנסים לערוץ.")
HELP = {
    "mv": "🎬 מחסן הסרטים\n\nבפעם הראשונה שמישהו מקבל סרט, הבוט שומר עותק בערוץ. מאז הסרט נשלח משם, גם אם הקבוצה "
          "מחקה אותו. סרטונים שתעלו או תעבירו לערוץ נכנסים לקטלוג לבד.\n\n" + STEPS.format(name="מחסן סרטים",
                                                                                              button="🎬 סרטים"),
    "mu": "🎵 מחסן השירים\n\nכל שיר בספרייה נשמר בערוץ פעם אחת, לא בשרת ולא בטלפון. שירים שתעלו או תעבירו לערוץ "
          "(קובץ שמע עם שם שיר ושם אמן) נכנסים לספרייה לבד.\n\n" + STEPS.format(name="מחסן שירים", button="🎵 שירים"),
}


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class StoresUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.offers: dict[int, str] = {}          # channel id -> title, waiting for the admin's answer
        self.waiting: dict[int, str] = {}         # admin -> "mv" / "mu": the next forwarded post picks the channel

    def _get(self, kind: str):
        return self.hub.movies if kind == "mv" else self.hub.music

    def status_lines(self) -> list[str]:
        mv, mu = self.hub.movies.store(), self.hub.music.store()
        out = []
        out.append(f"🎬 סרטים: «{mv['title']}» · {self.hub.movies.store_count():,} קבצים" if mv else "🎬 סרטים: עוד לא הוגדר")
        out.append(f"🎵 שירים: «{mu['title']}» · {self.hub.music.stats()['songs']:,} שירים" if mu else "🎵 שירים: עוד לא הוגדר")
        return out

    async def screen(self, uid: int, chat: int) -> None:
        lines = ["📦 ערוצי המחסן",
                 "ערוצים פרטיים שבהם הבוט שומר עותק של הקבצים, כדי שיישארו גם אם הקבוצה תמחק אותם.", ""]
        lines += self.status_lines()
        rows = [[_b("🎬 מחסן סרטים", "sc:help:mv"), _b("🎵 מחסן שירים", "sc:help:mu")], [_b("⬅️ חזרה", "ad:back")]]
        await self.bot._send(chat, "\n".join(lines), reply_markup={"inline_keyboard": rows})

    # ------------------------------------------------------------------ the bot was added to / removed from a channel
    async def on_my_chat_member(self, upd: dict) -> None:
        chat = upd.get("chat") or {}
        who = (upd.get("from") or {}).get("id")
        new = upd.get("new_chat_member") or {}
        if chat.get("type") != "channel":
            return
        cid, title = chat.get("id"), chat.get("title", "")
        if new.get("status") in ("left", "kicked"):
            gc = getattr(self.hub, "genre_channel", None)        # 2.39.0 (ד.3): a genre channel is cleaned like a group
            if gc is not None and gc.mirror(cid):
                gc.remove(cid)
            ad = getattr(self.hub, "adult", None)
            if ad is not None and (ad.vault() or {}).get("chat_id") == cid:
                ad.clear_vault()
            for kind in ("mv", "mu"):
                if self._get(kind).is_store(cid):
                    self._get(kind).clear_store()
                    await self.hub.notify_admins(
                        f"⚠️ הבוט הוסר מערוץ {KIND_HE[kind]} «{title}». קבצים חדשים לא יישמרו שם עד שתגדירו ערוץ "
                        "חדש (⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן). מה שכבר שמור ממשיך לעבוד.")
            return
        ui = getattr(self.bot, "adult_ui", None)
        if new.get("status") != "administrator" or not who or not self.hub.is_admin(who):
            if ui is not None and new.get("status") == "administrator" and who:      # (ט.6) him only, even if not a bot admin
                await ui.ask_vault(upd, cid, title or "ערוץ", "channel")
            return
        if not new.get("can_post_messages", True):
            await self.hub.tg.send_message(who, f"הוספת אותי לערוץ «{title}», אבל בלי הרשאת פרסום. "
                                                "כדי לשמור שם קבצים צריך לתת לי \"פרסום הודעות\".")
            return
        await self.offer(who, cid, title or "ערוץ", can_post=bool(new.get("can_post_messages", True)))
        if ui is not None:                                  # (ד.4 / ט.6) after the existing question: is it my vault?
            await ui.ask_vault(upd, cid, title or "ערוץ", "channel")

    async def offer(self, uid: int, cid: int, title: str, kind: str = "", can_post: bool = True) -> None:
        self.offers[cid] = title
        cur = [f"{KIND_HE[k]} עכשיו: «{self._get(k).store()['title']}»" for k in ("mv", "mu")
               if self._get(k).store() and self._get(k).store()["id"] != cid]
        if kind:
            rows = [[_b("✅ כן", f"sc:{kind}:{cid}"), _b("❌ לא", "sc:no")]]
            text = f"📦 אני מנהל בערוץ «{title}». להשתמש בו כ{KIND_HE[kind][2:]}?"
        else:
            rows = [[_b("🎬 סרטים", f"sc:mv:{cid}"), _b("🎵 שירים", f"sc:mu:{cid}")]]
            if can_post and features.on("genre_channel"):          # 2.39.0 (ד): a channel of chosen genres
                rows.append([_b("🎭 ערוץ ז'אנרים", f"sc:gx:{cid}")])
            rows.append([_b("❌ ערוץ רגיל", "sc:no")])
            text = f"📦 הוספת אותי לערוץ «{title}». הוא מחסן?\nבחרו מה יישמר בו (בשקט, בלי התראות)."
        if cur:
            text += "\n\n" + "\n".join(cur) + "\nמה שכבר שמור שם ממשיך לעבוד."
        await self.bot._send(uid, text, reply_markup={"inline_keyboard": rows})

    # ------------------------------------------------------------------ forward a post from the channel
    def wants_forward(self, uid: int, m: dict) -> bool:
        if uid not in self.waiting:
            return False
        o = m.get("forward_origin") or {}
        return o.get("type") == "channel" or bool(m.get("forward_from_chat"))

    async def on_forward(self, uid: int, chat: int, m: dict) -> None:
        kind = self.waiting.pop(uid, "")
        ch = (m.get("forward_origin") or {}).get("chat") or m.get("forward_from_chat") or {}
        if ch.get("type") != "channel":
            return await self.bot._send(chat, "זו לא הודעה מערוץ. נסו שוב מ-📦 ערוצי המחסן.")
        try:
            me = await self.hub.tg.call("getMe")
            member = await self.hub.tg.call("getChatMember", chat_id=ch["id"], user_id=me["id"])
        except TGError:
            return await self.bot._send(chat, "אני לא חבר בערוץ הזה. הוסיפו אותי כמנהל ונסו שוב.\n\n" + HELP.get(kind, ""))
        if member.get("status") != "administrator" or not member.get("can_post_messages", False):
            return await self.bot._send(chat, "אני בערוץ, אבל לא מנהל עם הרשאת פרסום. תנו לי \"פרסום הודעות\" ונסו שוב.")
        await self.offer(uid, ch["id"], ch.get("title", "ערוץ"), kind)

    # ------------------------------------------------------------------ buttons
    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        if act == "help" and len(parts) > 2 and parts[2] in HELP:
            self.waiting[uid] = parts[2]
            cur = self._get(parts[2]).store()
            head = f"עכשיו: «{cur['title']}» ✅\n\n" if cur else ""
            await self.bot._send(chat, head + HELP[parts[2]], reply_markup={"inline_keyboard": [[_b("⬅️ חזרה", "ad:stores")]]})
            return ""
        if act == "no":
            await self.bot._send(chat, "בסדר, לא שיניתי כלום.")
            return ""
        if act == "gx" and len(parts) > 2:                   # 2.39.0 (ד): a genre channel
            cid = int(parts[2])
            gc = getattr(self.hub, "genre_channel", None)
            if gc is None:
                return "לא זמין"
            await gc.start(uid, chat, cid, self.offers.pop(cid, "ערוץ"))
            return ""
        if act in ("mv", "mu") and len(parts) > 2:
            cid = int(parts[2])
            title = self.offers.pop(cid, "ערוץ")
            try:
                me = await self.hub.tg.call("getMe")
                member = await self.hub.tg.call("getChatMember", chat_id=cid, user_id=me["id"])
                if member.get("status") != "administrator":
                    raise TGError("getChatMember", "not admin")
            except TGError:
                await self.bot._send(chat, "אני כבר לא מנהל בערוץ הזה. הוסיפו אותי שוב ונסו.")
                return "לא בוצע"
            other = "mu" if act == "mv" else "mv"
            if self._get(other).is_store(cid):
                self._get(other).clear_store()            # one channel, one kind
            self._get(act).set_store(cid, title)
            done = ("✅ «{t}» הוא עכשיו מחסן הסרטים. מעכשיו כל סרט שנשלח בפעם הראשונה נשמר שם, וסרטונים שתעלו "
                    "לשם נכנסים לקטלוג." if act == "mv" else
                    "✅ «{t}» הוא עכשיו מחסן השירים. שירים חדשים נשמרים שם, ושירים שתעלו לשם נכנסים לספרייה.")
            await self.bot._send(chat, done.format(t=title),
                                 reply_markup={"inline_keyboard": [[_b("📦 ערוצי המחסן", "ad:stores")]]})
            return "נשמר"
        return ""
