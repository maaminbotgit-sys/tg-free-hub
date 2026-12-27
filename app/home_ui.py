"""The bot's front door: the short keyboard, the home card (/start), "⋯ עוד", help by topic, the jobs screen,
"🧹 ניקוי הצ'אט" and errors that come with a button that fixes them.

Every screen has the same shape: a title line, two or three short lines, then buttons."""
import re

from . import features
from .credits import credits_line
from .telegram import TGError
from .version import APP_VERSION


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def _w(text: str, url: str) -> dict:
    return {"text": text, "web_app": {"url": url}}


# the keyboard under the text box (2.50.0): ⚙️ ניהול, 📋 המשימות שלי and ⋯ עוד - everything else is in "⋯ עוד"
K_MOVIES, K_MUSIC, K_DL, K_AI, K_MORE, K_ADMIN, K_STOP, K_JOBS = (
    "🎬 סרטים", "🎵 מוזיקה", "⬇️ הורדות", "🤖 שאל את ה-AI", "⋯ עוד", "⚙️ ניהול", "🛑 עצירת חירום", "📋 המשימות שלי")
NEW_LABELS = {K_MOVIES: "movies", K_MUSIC: "music", K_DL: "download", K_AI: "ai", K_MORE: "more", K_ADMIN: "admin",
              K_STOP: "stop", K_JOBS: "jobs"}
KEYBOARD_VERSION = "3"

HELP_TOPICS = [
    ("movies", "🎬 סרטים"), ("music", "🎵 מוזיקה"), ("dl", "⬇️ הורדות"), ("ai", "🤖 AI ומודלים"),
    ("files", "🔎 קבצים ומשימות"), ("apk", "📱 אפליקציות APK"), ("admin", "🔧 פקודות מנהל"),
]
HELP = {
    "movies": ("🎬 סרטים",
               "כל הסרטים והסדרות מהקבוצות, עם פוסטרים, ז'אנרים וחיפוש.\n\n"
               "• הכפתור 🎬 סרטים פותח את האפליקציה\n"
               "• /movies שם - חיפוש מהיר בצ'אט\n"
               "• לוחצים על סרט ← מקבלים את הקובץ כאן"),
    "music": ("🎵 מוזיקה",
              "נגן בסגנון ספוטיפיי: חיפוש, מצעדים, מילים מסונכרנות וייבוא פלייליסטים.\n\n"
              "• הכפתור 🎵 מוזיקה פותח את הנגן\n"
              "• שיר מתנגן בלי לרדת לטלפון. רק ⬇️ שומר אותו אצלכם\n"
              "• ייבוא: מדביקים קישור לפלייליסט מספוטיפיי או מדיזר"),
    "dl": ("⬇️ הורדות",
           "שולחים קישור (יוטיוב, טיקטוק, אינסטגרם, קובץ ישיר) ומקבלים את הקובץ.\n\n"
           "• /dl קישור - וידאו באיכות ברירת המחדל\n"
           "• /dl קישור mp3 - שמע בלבד | /dl קישור 1080 - איכות אחרת\n"
           "• /dlprefs - איכות ופורמט ברירת מחדל\n"
           "• קישור שכבר הורד נשלח שוב מיד, בלי להוריד מחדש"),
    "ai": ("🤖 AI ומודלים",
           "כל הודעה רגילה נשלחת לעוזר ה-AI.\n\n"
           "• /model - בחירת המודל (Gemini, Claude, GPT ועוד)\n"
           "• /video נושא - סרטון קצר עם AI\n"
           "• /reset - שיחה חדשה | /history - ההיסטוריה שלי"),
    "files": ("🔎 קבצים ומשימות",
              "• /search מילים - חיפוש קבצים וסרטונים\n"
              "• /jobs - המשימות שלי (מתעדכן לבד כל 3 שניות)\n"
              "• /cancel מספר - ביטול משימה\n"
              "• 🧹 ניקוי הצ'אט - מוחק תפריטים והודעות ישנות, הקבצים נשארים"),
    "apk": ("📱 אפליקציות APK",
            "בונה אפליקציות אנדרואיד מאתר, מקובץ zip או מתיאור, בחשבון ה-GitHub שלכם.\n\n"
            "• /github טוקן - חיבור (ההודעה נמחקת)\n"
            "• /apk - המסך הראשי | /apk new - אפליקציה חדשה\n"
            "• שדרג את שם-האפליקציה: מה לשנות - שדרוג ישר מהצ'אט"),
    "admin": ("🔧 פקודות מנהל",
              "רוב הדברים נמצאים בכפתור ⚙️ ניהול. פקודות שימושיות:\n\n"
              "• /catalog - עדכון קטלוג הסרטים | /settmdb מפתח - פוסטרים\n"
              "• /addkey ספק מפתח - מפתח AI | /providers - הספקים\n"
              "• /login - חיבור חשבון הטלגרם | /groups - קבוצות\n"
              "• /settings - הגדרות | /users - משתמשים\n"
              "• /selftest - בדיקה אמיתית | /logs - לוג | /restart\n"
              "• עדכון גרסה: שולחים לבוט את קובץ ה-zip"),
}

# a refusal or a missing setup -> the button that fixes it (admin buttons only for admins)
FIXES = [
    (re.compile(r"חשבון הטלגרם|TG_API|סשן|/login", re.I), ("🔑 חיבור חשבון טלגרם", "ad:login"), True),
    (re.compile(r"משימות פעילות|/cancel"), ("📋 המשימות שלי", "cj:all"), False),
    (re.compile(r"GitHub|גיטהאב", re.I), ("🔑 חיבור GitHub", "ak:gh"), False),
    (re.compile(r"ערוץ המחסן|ערוץ מחסן"), ("📦 ערוץ המחסן", "mu:storehelp"), True),
    (re.compile(r"TMDB", re.I), ("🎬 קטלוג הסרטים", "ad:movies"), True),
    (re.compile(r"מנוע AI|מנועי ה-AI|מפתח", re.I), ("🧠 מודלים ומפתחות", "ad:models"), True),
    (re.compile(r"קישור|URL|http", re.I), ("❓ איך מורידים", "hp:dl"), False),
]


def fix_rows(text: str, admin: bool) -> list:
    for rx, (label, data), admin_only in FIXES:
        if rx.search(text or "") and (admin or not admin_only):
            return [[_b(label, data), _b("❓ עזרה", "hp:home")]]
    return [[_b("❓ עזרה", "hp:home")]]


class HomeUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot

    @property
    def cards(self):
        return self.hub.cards

    # ------------------------------------------------------------------ keyboard
    def keyboard(self, admin: bool) -> dict:
        """2.50.0: only ⚙️ ניהול (admins), 📋 המשימות שלי and ⋯ עוד; movies, music, downloads and the AI are in ⋯ עוד."""
        rows = ([[{"text": K_ADMIN}, {"text": K_JOBS}], [{"text": K_MORE}]] if admin
                else [[{"text": K_JOBS}, {"text": K_MORE}]])
        if admin and self.hub.s.phone_enabled:
            rows.append([{"text": K_STOP}])
        return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True,
                "input_field_placeholder": "כתבו שאלה, קישור, או בחרו למטה…"}

    async def give_keyboard(self, uid: int, chat: int, text: str) -> None:
        """Sends the keyboard (kept by "🧹 ניקוי הצ'אט", so the keyboard never disappears)."""
        m = await self.hub.tg.send_message(chat, text, reply_markup=self.keyboard(self.hub.is_admin(uid)))
        mid = m.get("message_id") if isinstance(m, dict) else None
        self.cards.record(chat, mid, "msg", keep=True)
        self.hub.db.meta_set(f"kb:{uid}", KEYBOARD_VERSION)

    async def maybe_new_keyboard(self, uid: int, chat: int) -> None:
        """Users who still have the old, long keyboard get the new one once."""
        if self.hub.db.meta_get(f"kb:{uid}", "") != KEYBOARD_VERSION:
            await self.give_keyboard(uid, chat, "⌨️ המקלדת התחדשה: " + ("⚙️ ניהול, " if self.hub.is_admin(uid) else "")
                                     + "📋 המשימות שלי ו-⋯ עוד. סרטים, מוזיקה, הורדות ו-AI נמצאים ב-⋯ עוד.")

    # ------------------------------------------------------------------ home card
    def _numbers(self) -> list[str]:
        out = []
        try:
            st = self.hub.movies.stats_soon()                 # 2.36.0: never waits for a big catalog
            if st and st["titles"]:
                out.append(f"🎬 {st['movies']:,} סרטים · {st['series']:,} סדרות")
        except Exception:  # noqa: BLE001 - the home card shows what it can
            pass
        try:
            songs = self.hub.music.stats()["songs"]
            if songs:
                out.append(f"🎵 {songs:,} שירים מוכנים להאזנה")
        except Exception:  # noqa: BLE001
            pass
        return out

    def home_rows(self, uid: int) -> list:
        s, admin = self.hub.s, self.hub.is_admin(uid)
        if s.public_url:
            rows = [[_w("🎬 סרטים", s.public_url + "/movies.html"), _w("🎵 מוזיקה", s.public_url + "/music.html")]]
        else:
            rows = [[_b("🎬 סרטים", "hm:movies"), _b("🎵 מוזיקה", "hm:music")]]
        rows += [[_b("⬇️ הורדה מקישור", "hm:download"), _b("🤖 שאלה ל-AI", "hm:ai")],
                 [_b("📋 המשימות שלי", "hm:jobs"), _b("⋯ עוד", "hm:more")],
                 [_b("❓ עזרה", "hp:home")] + ([_b("⚙️ ניהול", "hm:admin")] if admin else [])]
        return rows

    async def home(self, uid: int, chat: int, first_name: str = "", keyboard: bool = False) -> None:
        if keyboard:
            hello = f"👋 שלום {first_name}!" if first_name else "👋 שלום!"
            await self.give_keyboard(uid, chat, hello)
        from . import wave3
        lines = ["🏠 מסך הבית", "סרטים, מוזיקה, הורדות ועוזר AI, הכול כאן."] + [""] + self._numbers()
        if features.on("shabbat_mode") and wave3.is_shabbat():
            lines.append("🕯️ שבת שלום. הבוט פועל, אבל ייתכן שתשובות של המנהל יתעכבו עד מוצאי שבת.")
        if features.on("status_chip") and self.hub.jobs.active("catalog"):
            lines.append("🔄 קטלוג הסרטים מתעדכן עכשיו.")
        lines.append("כתבו כל שאלה בצ'אט, או בחרו:")
        rows = self.home_rows(uid)
        last = wave3.last(self.hub.db, uid)
        if last:
            rows = [[_b(("↩️ להמשיך: " + last)[:60], "hm:last")]] + rows
        await self.cards.screen(chat, "\n".join(x for x in lines if x is not None), rows)

    async def more(self, uid: int, chat: int) -> None:
        s = self.hub.s
        if s.public_url:                                                    # 2.50.0: what left the keyboard is here
            rows = [[_w("🎬 סרטים", s.public_url + "/movies.html"), _w("🎵 מוזיקה", s.public_url + "/music.html")]]
        else:
            rows = [[_b("🎬 סרטים", "hm:movies"), _b("🎵 מוזיקה", "hm:music")]]
        rows += [[_b("⬇️ הורדה מקישור", "hm:download"), _b("🤖 שאלה ל-AI", "hm:ai")],
                 [_b("🔎 חיפוש קבצים", "hm:search"), _b("📋 המשימות שלי", "hm:jobs")],
                [_b("🎬 סרטון עם AI", "hm:video"), _b("💬 ההיסטוריה שלי", "hm:history")],
                [_b("🧠 בחירת מודל", "hm:model"), _b("⚙️ איכות הורדות", "dp:open")]]
        extra = []
        if self.hub.apk.can_use(uid):
            extra.append(_b("📱 בניית APK", "hm:apk"))
        if s.public_url:
            extra.append(_w("📂 האפליקציה", s.public_url))
        if extra:
            rows.append(extra)
        rows += self.hub.plugins.menu_rows(self.hub.is_admin(uid))          # buttons of installed plugins
        rows.append([_b("❓ עזרה", "hp:home"), _b("🧹 ניקוי הצ'אט", "cj:clean")])
        small = []
        if features.on("hide_keyboard"):
            small.append(_b("⌨️ הסתרת המקלדת", "hm:hidekb"))
        if features.on("surprise_me"):
            small.append(_b("🎲 תפתיעו אותי", "hm:surprise"))
        if small:
            rows.append(small)
        rows.append([_b("🏠 מסך הבית", "hm:home")])
        await self.cards.screen(chat, f"⋯ עוד\nסרטים, מוזיקה, הורדות, AI וכל השאר. (גרסה {APP_VERSION})", rows)

    async def ai_hint(self, chat: int) -> None:
        await self.cards.screen(chat, "🤖 שאלה ל-AI\nפשוט כתבו את השאלה בצ'אט, ואענה. אפשר גם לשלוח קישור לסרטון, "
                                      "לבקש סיכום או תרגום.",
                                [[_b("🧠 בחירת מודל", "hm:model"), _b("🧹 שיחה חדשה", "hm:reset")]])

    # ------------------------------------------------------------------ help
    async def help(self, uid: int, chat: int, topic: str = "home") -> None:
        admin, apk = self.hub.is_admin(uid), self.hub.apk.can_use(uid)
        if topic in HELP and (topic != "admin" or admin) and (topic != "apk" or apk):
            title, body = HELP[topic]
            if topic == "admin":
                body += "\n" + "\n".join(f"• /{c} - {v[2]}" for c, v in self.hub.plugins.registry.commands.items() if v[2])
            return await self.cards.screen(chat, f"{title}\n\n{body.strip()}", [[_b("⬅️ לכל הנושאים", "hp:home")]])
        topics = [t for t in HELP_TOPICS if (t[0] != "admin" or admin) and (t[0] != "apk" or apk)]
        rows = [[_b(a[1], f"hp:{a[0]}") for a in topics[i:i + 2]] for i in range(0, len(topics), 2)]
        rows.append([_b("🏠 מסך הבית", "hm:home")])
        foot = "\n\n" + credits_line() + " · /about" if features.on("credits_footer") else ""
        await self.cards.screen(chat, "❓ עזרה\nבחרו נושא. אין צורך לזכור פקודות: הכול גם בכפתורים." + foot, rows)

    # ------------------------------------------------------------------ jobs and cleaning
    async def jobs(self, uid: int, chat: int) -> None:
        jobs = self.hub.jobs
        fr = jobs.list_frame(uid)
        mid = await self.cards.screen(chat, fr.text, fr.rows)
        if mid and not fr.done:
            self.cards.live(chat, mid, lambda: jobs.list_frame(uid), key=f"jobs:{chat}", title="📋 המשימות שלי")

    async def on_job_callback(self, uid: int, chat: int, data: str) -> str:
        jobs = self.hub.jobs
        _, act, arg = (data.split(":", 2) + ["", ""])[:3]
        if act == "x":
            ok = arg.isdigit() and jobs.cancel(uid, int(arg))
            self.cards.poke(f"job:{arg}")
            self.cards.poke(f"jobs:{chat}")
            return "🛑 מבטל…" if ok else "המשימה כבר הסתיימה"
        if act == "all":
            await self.jobs(uid, chat)
            return ""
        if act == "log":
            j = jobs.items.get(int(arg)) if arg.isdigit() else None
            if not j or j.user_id != uid:
                return "הלוג כבר לא זמין"
            body = "\n".join([f"{j.name()} · משימה #{j.id}", j.title or j.label, ""] + j.log +
                             (["", "תוצאה:", j.result] if j.result else []))
            await self.hub.tg.send_document_bytes(chat, f"log-{j.kind}-{j.id}.txt", body.encode("utf-8"),
                                                  f"📄 הלוג של משימה #{j.id}")
            return "נשלח"
        if act == "re":
            try:
                j = jobs.retry(uid, int(arg)) if arg.isdigit() else None
            except Exception as e:  # noqa: BLE001 - JobError: shown as a toast
                return str(e)[:180]
            return f"🔁 התחלתי שוב (משימה #{j.id})" if j else ""
        if act == "clean":
            n = await self.clean(chat)
            return f"🧹 נוקו {n} הודעות" if n else "הצ'אט כבר נקי"
        return ""

    async def clean(self, chat: int) -> int:
        return await self.cards.clean(chat)

    async def error(self, uid: int, chat: int, text: str) -> None:
        try:
            await self.cards.screen(chat, f"❌ {text}", fix_rows(text, self.hub.is_admin(uid)))
        except TGError:
            pass
