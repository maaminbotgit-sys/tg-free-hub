"""Long-polling mode: no public URL needed (ideal for running on a phone in Termux or on a home PC)."""
import asyncio
import logging

from .telegram import TG, TGError

log = logging.getLogger("poll")
ALLOWED = ["message", "callback_query", "channel_post", "my_chat_member", "inline_query", "poll_answer"]


async def poll_once(bot, tg: TG, offset: int, timeout: int = 30) -> int:
    updates = await tg.call("getUpdates", http_timeout=timeout + 15, timeout=timeout, offset=offset,
                            allowed_updates=ALLOWED)
    tasks = []
    for u in updates:
        offset = max(offset, u["update_id"] + 1)
        tasks.append(asyncio.create_task(bot.handle(u)))
    return offset


async def poll_loop(bot, tg: TG) -> None:
    try:
        await tg.call("deleteWebhook")
    except TGError as e:
        log.error("deleteWebhook failed: %s", e)
    offset = 0
    while True:
        try:
            offset = await poll_once(bot, tg, offset)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - network drops are normal on a phone
            log.warning("poll error: %s", e)
            await asyncio.sleep(5)


# the "/" menu. Everyone sees the user commands; each admin also sees the admin commands (in their own chat only)
USER_COMMANDS = [
    ("start", "🏠 מסך הבית"),
    ("movies", "🎬 הסרטים והסדרות"),
    ("music", "🎵 נגן המוזיקה"),
    ("dl", "⬇️ הורדה מקישור (אפשר: mp3, 1080)"),
    ("jobs", "📋 המשימות שלי (מתעדכן לבד)"),
    ("search", "🔎 חיפוש קבצים וסרטונים"),
    ("model", "🧠 בחירת מודל AI"),
    ("dlprefs", "⚙️ איכות ופורמט להורדות"),
    ("video", "🎞 סרטון קצר עם AI"),
    ("history", "💬 ההיסטוריה שלי"),
    ("reset", "🧹 שיחה חדשה עם ה-AI"),
    ("clean", "🧽 ניקוי הצ'אט (הקבצים נשארים)"),
    ("help", "❓ עזרה לפי נושאים"),
]
APK_COMMAND = ("apk", "📱 בניית אפליקציית אנדרואיד (APK)")
ADMIN_COMMANDS = [
    ("admin", "⚙️ מסך הניהול"),
    ("selftest", "🧪 בדיקה אמיתית: עדכון, APK, גיבוי קוד"),
    ("update", "⬆️ עדכון גרסה וחזרה לגרסה קודמת"),
    ("stores", "📦 ערוצי המחסן: סרטים ושירים"),
    ("catalog", "🎬 עדכון קטלוג הסרטים"),
    ("settings", "🔧 הגדרות"),
    ("users", "👤 משתמשים מורשים"),
    ("coderepo", "💾 הקוד של הבוט ב-GitHub"),
    ("github", "🔑 חיבור GitHub למפעל ה-APK"),
    ("providers", "🧠 ספקי AI ומפתחות"),
    ("usage", "📈 שימוש ועלויות"),
    ("sources", "📚 בחירת קבוצות לסרטים ולמוזיקה"),
    ("new", "✨ הרעיונות החדשים, הפעלה וכיבוי"),
    ("groups", "👥 קבוצות טלגרם שנסרקו"),
    ("grouplinks", "🔗 קישורים לכל הקבוצות והערוצים שנסרקים"),
    ("botlinks", "🔗 קישורים לקבוצות שהבוט מנהל או חבר בהן"),
    ("roles", "🗂 התפקיד של כל קבוצה (מחסן, ז'אנרים, מבוגרים...)"),
    ("scanaccount", "🧑‍💻 חשבון הסריקה: חיבור ומצב"),
    ("scanqr", "📷 חיבור חשבון הסריקה עם QR"),
    ("crew", "🤖 בוטים עוזרים וסידור כל המחסן"),
    ("backup", "💾 גיבוי עכשיו"),
    ("logs", "📜 לוג אחרון"),
    ("doctor", "🩺 בדיקת תקינות"),
    ("restart", "🔄 הפעלה מחדש"),
]


def command_lists(apk_for_all: bool = False, core=None) -> tuple[list[dict], list[dict]]:
    """-> (what every user sees, what an admin sees). Ideas that are on add their own commands (surface adapter)."""
    users = USER_COMMANDS + ([APK_COMMAND] if apk_for_all else [])
    admins = [("admin", ADMIN_COMMANDS[0][1])] + USER_COMMANDS + [APK_COMMAND] \
        + ADMIN_COMMANDS[1:] + [("feat", "🧩 תכונות ורעיונות (מתגים)")]
    if core is not None:
        from .registry import surfaces as sf
        users = users + sf.bot_commands(core.reg, core.policy, False)
        admins = admins + sf.bot_commands(core.reg, core.policy, True)

    def as_dicts(lst):
        seen, out = set(), []
        for c, d in lst:
            if c not in seen:
                seen.add(c)
                out.append({"command": c, "description": d[:256]})
        return out[:100]                       # Telegram: up to 100 commands
    return as_dicts(users), as_dicts(admins)


async def setup_commands(tg: TG, admin_ids=(), apk_for_all: bool = False, core=None) -> None:
    users, admins = command_lists(apk_for_all, core)
    try:
        await tg.call("setMyCommands", commands=users)
    except TGError as e:
        log.error("setMyCommands failed: %s", e)
    for a in sorted(admin_ids or ()):
        try:
            await tg.call("setMyCommands", commands=admins, scope={"type": "chat", "chat_id": a})
        except TGError as e:                     # an admin who never opened the bot: no chat yet
            log.warning("admin commands for %s: %s", a, e)
