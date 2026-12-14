"""/coderepo: the copy of the bot's own code on GitHub (admins only)."""
import asyncio
import logging
import time

from .selfsync import TOKEN_URL, SyncError

log = logging.getLogger("coderepo.ui")

HELP = (
    "💾 הקוד של הבוט ב-GitHub\n\n"
    "אחרי כל עדכון (מהשרת או דרך הבוט) הבוט שומר את הקוד שלו בריפו פרטי בחשבון GitHub נפרד, עם תגית לכל גרסה. "
    "לא נשלחים .env, הנתונים, סשנים או מפתחות, ואם נמצא סוד בתוך קובץ לא נשלח כלום.\n\n"
    "1. לחץ על הכפתור למטה. ייפתח דף יצירת טוקן, וההרשאה repo כבר מסומנת. כדאי להיות מחובר בדפדפן לחשבון ה-GitHub "
    "שבו רוצים לשמור את הקוד.\n"
    "2. בחר תוקף ולחץ Generate token.\n"
    "3. שלח לי: /coderepo הטוקן\n\n"
    "ההודעה עם הטוקן נמחקת מיד, והטוקן נשמר מוצפן. הוא נפרד מהטוקן של מפעל ה-APK."
)


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def _ago(ts: float) -> str:
    s = time.time() - ts
    if s < 120:
        return "עכשיו"
    if s < 3600:
        return f"לפני {int(s // 60)} דקות"
    if s < 86400:
        return f"לפני {int(s // 3600)} שעות"
    return f"לפני {int(s // 86400)} ימים"


class CodeRepoUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.tg = hub.tg
        self._tasks: set[asyncio.Task] = set()

    @property
    def sync(self):
        return self.hub.selfsync

    async def say(self, chat: int, text: str, rows=None):
        kw = {"reply_markup": {"inline_keyboard": rows}} if rows else {}
        return await self.bot._send(chat, text, **kw)          # an answer to a button: a screen (edited in place)

    async def screen(self, chat: int) -> None:
        s = self.sync.status()
        if not s["connected"]:
            await self.say(chat, HELP, [[{"text": "🔑 יצירת טוקן ב-GitHub", "url": TOKEN_URL}]])
            return
        lines = [f"💾 הקוד של הבוט ב-GitHub\n\nחשבון: @{s['login']}\nריפו: {s['repo']} ({'פרטי' if s['private'] else 'ציבורי'})",
                 f"גרסה פעילה: {s['version']}"]
        if s["last"]:
            lines.append(f"נשמרה לאחרונה: {s['last']} · {_ago(s['at'])}" + (f" · קומיט {s['sha'][:7]}" if s["sha"] else ""))
        else:
            lines.append("עוד לא נשמרה גרסה.")
        if s["error"]:
            lines.append(f"\n⚠️ הניסיון האחרון נכשל: {s['error'][:300]}")
        lines.append("\nהשמירה קורית לבד אחרי כל עדכון. לשינוי שם הריפו: /coderepo repo שם-חדש")
        rows = [[_b("⬆️ שמור עכשיו", "cr:now"), _b("🔒 פרטי" if s["private"] else "🌍 ציבורי", "cr:priv")],
                [{"text": "🔗 הריפו ב-GitHub", "url": f"https://github.com/{s['repo']}"}],
                [_b("🔌 ניתוק", "cr:off")]]
        await self.say(chat, "\n".join(lines), rows)

    async def command(self, uid: int, chat: int, rest: str) -> None:
        r = rest.strip()
        if not r:
            return await self.screen(chat)
        low = r.lower()
        if low in ("off", "ניתוק"):
            self.sync.disconnect()
            await self.say(chat, "🔌 נותק. הטוקן נמחק מהבוט, והריפו ב-GitHub נשאר כמו שהוא.")
            return
        if low in ("now", "שמור", "עכשיו"):
            self._push(chat)
            return
        if low.startswith(("repo ", "ריפו ")):
            try:
                name = self.sync.set_repo(r.split(None, 1)[1])
            except SyncError as e:
                await self.say(chat, f"❌ {e}")
                return
            await self.say(chat, f"✅ הקוד יישמר בריפו {name}. לחץ שמור עכשיו כדי לשמור אותו שם.",
                           [[_b("⬆️ שמור עכשיו", "cr:now")]])
            return
        try:
            login = await self.sync.connect(r.split()[0])
        except SyncError as e:
            await self.say(chat, f"❌ {e}")
            return
        await self.say(chat, f"✅ מחובר לחשבון @{login}. הטוקן נשמר מוצפן וההודעה נמחקה.\nשומר עכשיו את הקוד של גרסה "
                             f"{self.sync.status()['version']}…")
        self._push(chat)

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        action = data.split(":", 1)[1]
        if action == "now":
            self._push(chat)
            return "שומר"
        if action == "priv":
            new = not self.sync.private()
            try:
                await self.sync.set_private(new)
            except SyncError as e:
                await self.say(chat, f"❌ {e}")
                return "לא בוצע"
            await self.screen(chat)
            return "פרטי" if new else "ציבורי"
        if action == "off":
            await self.say(chat, "לנתק? הטוקן יימחק מהבוט, והקוד יפסיק להישמר אחרי עדכונים. הריפו ב-GitHub נשאר.",
                           [[_b("✅ כן, נתק", "cr:offyes"), _b("❌ לא", "cr:back")]])
            return ""
        if action == "offyes":
            self.sync.disconnect()
            await self.say(chat, "🔌 נותק.")
            return ""
        if action == "back":
            await self.screen(chat)
        return ""

    def _push(self, chat: int) -> None:
        async def run():
            try:
                r = await self.sync.push()
            except SyncError as e:
                await self.say(chat, f"❌ {e}")
                return
            except Exception as e:  # noqa: BLE001
                log.exception("code push crashed")
                await self.hub.monitor.report(e, "שמירת הקוד ב-GitHub")
                await self.say(chat, "❌ השמירה נכשלה בגלל שגיאה פנימית. הדיווח נשלח.")
                return
            what = (f"{r['changed']} קבצים השתנו" + (f", {r['deleted']} נמחקו" if r["deleted"] else "")) \
                if r["changed"] or r["deleted"] else "לא היה שינוי מהשמירה הקודמת"
            await self.say(chat, f"💾 נשמר: {r['repo']} · v{self.sync.status()['version']} · קומיט {r['sha']}\n"
                                 f"{r['files']} קבצים ({what}). המקור: {r['where']}.",
                           [[{"text": "🔗 פתח ב-GitHub", "url": r["url"]}]])
        t = asyncio.create_task(run())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
