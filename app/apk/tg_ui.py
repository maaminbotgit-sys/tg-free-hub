"""The APK factory inside the Telegram chat: connect GitHub, new app wizard, app list and upgrades."""
import asyncio
import logging
import re

import time

from ..cards import Frame, bar, clock
from ..telegram import TGError
from . import naming
from .factory import KIND_HE, MODES_HE, ApkError, check_url
from .source import MAX_ZIP, SourceError, detect, read_zip

log = logging.getLogger("apk.ui")

TOKEN_URL = "https://github.com/settings/tokens/new?scopes=repo,workflow&description=apk-factory-bot"
TEXT_STEPS = {"name", "url", "desc", "slug", "up_ai", "up_url"}
MEDIA_STEPS = {"zip", "icon", "up_zip", "up_icon"}
STATUS_ICON = {"ok": "✅", "building": "⏳", "failed": "❌", "new": "•"}
UPGRADE_BY_NAME = re.compile(r"^\s*(?:/apk\s+)?(?:שדרג|עדכן)\s+(?:את\s+)?(?:האפליקציה\s+)?(.+?)\s*[:\-–]\s*(.+)$", re.S)
GITHUB_HELP = (
    "🔑 חיבור חשבון GitHub\n\n"
    "1. לחץ על הכפתור למטה (נפתח דף יצירת טוקן, עם ההרשאות repo ו-workflow כבר מסומנות).\n"
    "2. בחר תוקף (Expiration) ולחץ Generate token.\n"
    "3. העתק את הטוקן (מתחיל ב-ghp_) ושלח לי: /github הטוקן\n\n"
    "ההודעה עם הטוקן נמחקת מיד, והטוקן נשמר מוצפן.\n"
    "אפשר גם טוקן fine-grained (github_pat_): All repositories, ו-Read and write ב-Administration, Contents, "
    "Actions, Secrets ו-Workflows."
)


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class ApkUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.tg = hub.tg
        self.flows: dict[int, dict] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def f(self):
        return self.hub.apk

    # ------------------------------------------------------------------ routing helpers
    def wants_text(self, uid: int) -> bool:
        return self.flows.get(uid, {}).get("step") in TEXT_STEPS

    def wants_media(self, uid: int) -> bool:
        return self.flows.get(uid, {}).get("step") in MEDIA_STEPS

    def cancel(self, uid: int) -> None:
        self.flows.pop(uid, None)

    async def say(self, chat: int, text: str, rows=None):
        kw = {"reply_markup": {"inline_keyboard": rows}} if rows else {}
        return await self.bot._send(chat, text, **kw)          # an answer to a button: a screen (edited in place)

    def _spawn(self, chat: int, coro) -> None:
        async def guard():
            try:
                await coro
            except ApkError as e:
                await self.say(chat, f"❌ {e}")
            except TGError as e:
                log.warning("apk ui telegram error: %s", e)
            except Exception as e:  # noqa: BLE001
                log.exception("apk task crashed")
                await self.hub.monitor.report(e, "מפעל APK")
                await self.say(chat, "❌ משהו השתבש בזמן הבנייה. הדיווח נשלח למנהל.")
        t = asyncio.create_task(guard())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _progress(self, chat: int, first: str):
        mid = None
        try:
            m = await self.tg.send_message(chat, first)
            mid = (m or {}).get("message_id")
        except TGError:
            pass

        async def update(text: str):
            if mid:
                try:
                    await self.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text)
                    return
                except TGError:
                    pass
            await self.tg.send_message(chat, text)
        update.mid = mid
        return update

    async def build_frame(self, build_id: int) -> Frame:
        """The live card of a build: the steps on GitHub, refreshed every 3 seconds until the build ends."""
        b = self.hub.db.one("SELECT b.*, a.name, a.user_id, a.id aid FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id "
                            "WHERE b.id=?", (build_id,))
        if not b:
            return Frame("הבנייה לא נמצאה.", [], True)
        head = f"{b['name']} v{b['version']}"
        took = (b["finished"] or time.time()) - b["created"]
        app_btn = _b("📱 האפליקציה", f"ak:app:{b['aid']}")
        if b["status"] == "ok":
            return Frame(f"✅ {head} מוכנה\n⏱ {clock(took)} · הקובץ נשלח למטה.", [[app_btn, _b("📋 האפליקציות שלי", "ak:list")]],
                         True)
        if b["status"] not in ("queued", "running"):
            err = "\n".join((b["error"] or "").splitlines()[:3])
            return Frame(f"❌ הבנייה של {head} נכשלה\n{err}".strip(),
                         [[_b("🛠 תיקון אוטומטי", f"ak:fix:{b['id']}"), _b("🔁 נסה שוב", f"ak:retry:{b['id']}")],
                          [_b("📄 הלוג", f"ak:log:{b['id']}"), app_btn]], True)
        lines = [f"🚀 בונה את {head} ב-GitHub", KIND_HE.get(b["kind"], "")]
        try:
            steps = await self.f.live_steps(b["user_id"], b)
        except Exception:  # noqa: BLE001 - GitHub hiccup: the card waits for the next round
            steps = []
        p = None
        if steps:
            done = sum(1 for x in steps if x["status"] == "completed")
            p = done / len(steps)
            cur = next((i for i, x in enumerate(steps) if x["status"] != "completed"), len(steps))
            for x in steps[max(0, cur - 2):cur + 3]:            # where it is now: two before, two after
                icon = ("❌" if x["conclusion"] == "failure" else "✅") if x["status"] == "completed" else \
                    ("⏳" if x["status"] == "in_progress" else "○")
                lines.append(f"{icon} {x['name']}")
        else:
            lines.append("⏳ ממתין ש-GitHub יתחיל (עד דקה)…")
        lines.append((bar(p) + "  ·  " if p is not None else "") + f"⏱ {clock(took)}  ·  בדרך כלל 5 עד 10 דקות")
        return Frame("\n".join(x for x in lines if x), [[_b("🛑 ביטול הבנייה", f"ak:cancelb:{b['id']}"), app_btn]], False)

    async def _started(self, chat: int, b, progress=None) -> None:
        """The build started: one live card (the message that showed the preparation becomes it)."""
        cards = self.hub.cards
        fr = await self.build_frame(b["id"])
        mid = getattr(progress, "mid", None)
        if not (mid and await cards.edit(chat, mid, fr.text, fr.rows)):
            mid = await cards.send(chat, fr.text, fr.rows, kind="card")
        else:
            cards.record(chat, mid, "card")
        if mid:
            cards.live(chat, mid, lambda: self.build_frame(b["id"]), key=f"apk:{b['id']}", title=fr.text.splitlines()[0])

    # ------------------------------------------------------------------ entry points
    async def home(self, uid: int, chat: int) -> None:
        if not self.f.can_use(uid):
            await self.say(chat, "📱 בניית APK זמינה למנהלים בלבד.")
            return
        login = self.f.login(uid) if self.f.token(uid) else ""
        if not login:
            await self.say(chat, "📱 מפעל ה-APK\n\nבונה אפליקציות אנדרואיד מאתר, מקובץ zip או מתיאור, בחשבון ה-GitHub שלך. "
                                 "כל אפליקציה מקבלת ריפו משלה, וכל שדרוג יוצר גרסה חדשה שמתקינה על הקודמת.\n\n"
                                 "כדי להתחיל צריך לחבר את GitHub פעם אחת.",
                           [[{"text": "🔑 יצירת טוקן ב-GitHub", "url": TOKEN_URL}], [_b("❓ איך מחברים", "ak:gh")]]
                           + self._mini())
            return
        apps = self.f.apps(uid)
        priv = self.f.private_default(uid)
        rows = [[_b("➕ אפליקציה חדשה", "ak:new"), _b(f"📋 האפליקציות שלי ({len(apps)})", "ak:list")],
                [_b("🎬 הסרטים" + (" ⟳" if self.f.bot_app_row(uid, "movies") else ""), "ak:movies"),
                 _b("🎵 המוזיקה" + (" ⟳" if self.f.bot_app_row(uid, "music") else ""), "ak:botapp:music")]]
        if self.hub.is_admin(uid):
            rows[-1].append(_b("⚙️ ניהול" + (" ⟳" if self.f.bot_app_row(uid, "admin") else ""), "ak:botapp:admin"))
        rows += [
                [_b("🔒 ריפו חדש: פרטי" if priv else "🌍 ריפו חדש: ציבורי", "ak:defpriv"),
                 _b("🔄 ייבוא מ-GitHub", "ak:import")],
                [_b("🔌 ניתוק GitHub", "ak:ghoff")]]
        if self.hub.s.public_url:
            rows.insert(0, [{"text": "🖥 פתיחה במיני אפליקציה", "web_app": {"url": self.hub.s.public_url + "/apk.html"}}])
        await self.say(chat, f"📱 מפעל ה-APK\nמחובר ל-GitHub בתור @{login}\nאפליקציות: {len(apps)}\n\n"
                             "אפליקציות הבוט (כל אחת נפרדת): לחיצה בונה אותה. ⟳ = כבר נבנתה, ולחיצה בונה גרסה חדשה "
                             "שמותקנת על הקודמת.", rows)

    async def movies_app(self, uid: int, chat: int) -> None:
        await self.bot_app(uid, chat, "movies")

    async def bot_app(self, uid: int, chat: int, kind: str) -> None:
        """A page of the bot (movies, music, admin) as its own Android app, in one tap (a new version if it was
        built before: it installs over the old one)."""
        if not self.f.token(uid):
            return await self.home(uid, chat)
        if kind not in self.f.BOT_APPS or (kind == "admin" and not self.hub.is_admin(uid)):
            return await self.say(chat, "האפליקציה הזו זמינה למנהלים בלבד.")
        self.f.bot_app_url(kind)                       # no https address: a clear refusal before anything starts
        name = self.f.BOT_APP_HE[kind]
        icon = {"movies": "🎬", "music": "🎵", "admin": "⚙️"}[kind]
        again = bool(self.f.bot_app_row(uid, kind))
        progress = await self._progress(chat, f"{icon} מכין את {name}…" if not again else
                                        f"{icon} מכין גרסה חדשה של {name} (מותקנת על הקודמת)…")

        async def go():
            b = await self.f.bot_app(uid, kind, progress=progress)
            await self._started(chat, b, progress)
            await self.say(chat, "כשהאפליקציה מותקנת: פותחים אותה, לוחצים \"כניסה דרך טלגרם\" ומאשרים כאן בבוט. "
                                 "זה הכול, פעם אחת.")
        self._spawn(chat, go())

    async def command(self, uid: int, chat: int, rest: str) -> None:
        if not self.f.can_use(uid):
            await self.say(chat, "📱 בניית APK זמינה למנהלים בלבד.")
            return
        r = rest.strip()
        if not r:
            return await self.home(uid, chat)
        if r in ("new", "חדש", "חדשה"):
            return await self.start_new(uid, chat)
        if r in ("list", "רשימה"):
            return await self.app_list(uid, chat)
        if await self.maybe_upgrade_by_name(uid, chat, r, explicit=True):
            return
        await self.say(chat, "שימוש: /apk (מסך ראשי) | /apk new | /apk list | /apk שדרג שם-האפליקציה: מה לשנות")

    async def github_command(self, uid: int, chat: int, rest: str) -> None:
        if not self.f.can_use(uid):
            await self.say(chat, "📱 בניית APK זמינה למנהלים בלבד.")
            return
        r = rest.strip()
        if not r:
            await self.say(chat, GITHUB_HELP, [[{"text": "🔑 יצירת טוקן ב-GitHub", "url": TOKEN_URL}]])
            return
        if r.lower() in ("off", "ניתוק"):
            self.f.disconnect(uid)
            await self.say(chat, "🔌 GitHub נותק והטוקן נמחק מהבוט. הריפואים שלך ב-GitHub לא נגעו.")
            return
        try:
            me = await self.f.connect(uid, r.split()[0])
        except ApkError as e:
            await self.say(chat, f"❌ {e}")
            return
        await self.say(chat, f"✅ GitHub מחובר בתור @{me['login']}. הטוקן נשמר מוצפן וההודעה נמחקה.",
                       [[_b("➕ אפליקציה חדשה", "ak:new"), _b("🔄 ייבוא מ-GitHub", "ak:import")]])

    async def maybe_upgrade_by_name(self, uid: int, chat: int, text: str, explicit: bool = False) -> bool:
        """'שדרג את <שם>: <מה לשנות>' upgrades that app by description."""
        m = UPGRADE_BY_NAME.match(text or "")
        if not m or not self.f.can_use(uid) or not self.f.token(uid):
            return False
        apps = self.f.apps(uid)
        if not apps:
            return False
        row = self.f.find(uid, m.group(1))
        if not row:
            if not explicit:
                return False
            await self.say(chat, f"לא מצאתי אפליקציה בשם \"{m.group(1)[:40]}\".", [[_b("📋 האפליקציות שלי", "ak:list")]])
            return True
        self._upgrade(uid, chat, row["id"], "ai", request=m.group(2))
        return True

    # ------------------------------------------------------------------ new app wizard
    async def start_new(self, uid: int, chat: int) -> None:
        self.f.gh(uid)                                  # raises the "connect GitHub first" message
        self.flows[uid] = {"step": "source"}
        await self.say(chat, "➕ אפליקציה חדשה. ממה לבנות אותה?",
                       [[_b("🌐 מכתובת של אתר", "ak:src:url")], [_b("📦 מקובץ zip", "ak:src:zip")],
                        [_b("✨ מתיאור (ה-AI כותב)", "ak:src:ai")], [_b("❌ ביטול", "ak:cancel")]])

    async def ask_icon(self, uid: int, chat: int) -> None:
        self.flows[uid]["step"] = "icon"
        await self.say(chat, "🖼 רוצה אייקון משלך? שלח תמונה (ריבועית נראית הכי טוב).\n"
                             "או לחץ למטה ואכין אייקון מהאות הראשונה של השם.",
                       [[_b("✨ אייקון אוטומטי", "ak:icon:auto")], [_b("❌ ביטול", "ak:cancel")]])

    async def confirm(self, uid: int, chat: int) -> None:
        fl = self.flows[uid]
        fl["step"] = "confirm"
        login = self.f.login(uid) or "user"
        slug = fl.get("slug") or naming.slugify(fl["name"])
        priv = fl.get("private", self.f.private_default(uid))
        src = MODES_HE[fl["mode"]]
        if fl["mode"] == "url":
            src += f" · {fl['url']}"
        elif fl["mode"] in ("web", "native"):
            src = f"{MODES_HE[fl['mode']]} · {len(fl['files'])} קבצים"
        elif fl["mode"] == "ai":
            src += f" · \"{fl['desc'][:80]}{'…' if len(fl['desc']) > 80 else ''}\""
        icon = "תמונה שלך" if fl.get("icon") else ("מהפרויקט" if fl["mode"] == "native" else "אוטומטי")
        await self.say(chat, f"📱 {fl['name']}\n\nמקור: {src}\nאייקון: {icon}\n"
                             f"ריפו: {naming.repo_name(slug)} ({'פרטי' if priv else 'ציבורי'})\n"
                             f"חבילה: {naming.package_id(login, slug)}\nגרסה ראשונה: v{naming.FIRST_VERSION}\n\n"
                             "אם השם של הריפו תפוס, אוסיף לו מספר.",
                       [[_b("🚀 בנה עכשיו", "ak:go")],
                        [_b("✏️ שם הריפו", "ak:slug"), _b("🔒 פרטי" if priv else "🌍 ציבורי", "ak:priv")],
                        [_b("❌ ביטול", "ak:cancel")]])

    async def on_text(self, uid: int, chat: int, text: str) -> None:
        fl = self.flows.get(uid) or {}
        step = fl.get("step")
        t = text.strip()
        if step == "name":
            if not 1 <= len(t) <= 30:
                await self.say(chat, "השם צריך להיות באורך 1 עד 30 תווים. נסה שוב.")
                return
            fl["name"] = re.sub(r"\s+", " ", t)
            if fl["mode"] == "url":
                fl["step"] = "url"
                await self.say(chat, "🌐 שלח את כתובת האתר, למשל https://example.com")
            elif fl["mode"] == "zip":
                fl["step"] = "zip"
                await self.say(chat, "📦 שלח את קובץ ה-zip (עד 20MB).\nאתר: התיקייה שיש בה index.html. "
                                     "פרויקט אנדרואיד: התיקייה הראשית, זו שיש בה settings.gradle (בלי build ו-node_modules).")
            else:
                fl["step"] = "desc"
                await self.say(chat, "✨ תאר את האפליקציה: מה היא עושה, אילו מסכים יש בה, למי היא מיועדת ואיזה סגנון "
                                     "וצבעים אתה רוצה. ככל שתפרט יותר, התוצאה תהיה מדויקת יותר.")
        elif step == "url":
            try:
                fl["url"] = check_url(t)
            except ApkError as e:
                await self.say(chat, f"❌ {e}")
                return
            await self.ask_icon(uid, chat)
        elif step == "desc":
            if len(t) < 10:
                await self.say(chat, "כתוב קצת יותר: לפחות משפט שמתאר מה האפליקציה עושה.")
                return
            fl["desc"] = t[:4000]
            await self.ask_icon(uid, chat)
        elif step == "slug":
            fl["slug"] = naming.clean_slug(t)
            await self.confirm(uid, chat)
        elif step == "up_ai":
            self.flows.pop(uid, None)
            self._upgrade(uid, chat, fl["app"], "ai", request=t)
        elif step == "up_url":
            try:
                url = check_url(t)
            except ApkError as e:
                await self.say(chat, f"❌ {e}")
                return
            self.flows.pop(uid, None)
            self._upgrade(uid, chat, fl["app"], "url", url=url)

    async def _download(self, chat: int, m: dict) -> tuple[bytes, str, str] | None:
        if m.get("photo"):
            p = m["photo"][-1]
            return await self.tg.download(p["file_id"]), "photo.jpg", "image/jpeg"
        d = m.get("document") or {}
        if not d:
            return None
        if d.get("file_size", 0) > MAX_ZIP:
            await self.say(chat, "❌ הקובץ גדול מ-20MB. טלגרם לא מאפשרת לבוט להוריד קובץ גדול יותר.")
            return None
        return await self.tg.download(d["file_id"]), d.get("file_name", ""), d.get("mime_type", "")

    async def on_media(self, uid: int, chat: int, m: dict) -> None:
        fl = self.flows.get(uid) or {}
        step = fl.get("step")
        got = await self._download(chat, m)
        if not got:
            return
        data, name, mime = got
        is_image = mime.startswith("image/") or name.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
        if step in ("zip", "up_zip"):
            if is_image:
                await self.say(chat, "זו תמונה. כאן אני צריך קובץ zip.")
                return
            try:
                mode, files = detect(read_zip(data))
            except SourceError as e:
                await self.say(chat, f"❌ {e}")
                return
            if step == "up_zip":
                self.flows.pop(uid, None)
                self._upgrade(uid, chat, fl["app"], "zip", zip_bytes=data)
                return
            fl["mode"], fl["files"] = mode, files
            await self.say(chat, f"✅ קיבלתי {'פרויקט אנדרואיד' if mode == 'native' else 'אתר'} ({len(files)} קבצים).")
            if mode == "native":
                await self.confirm(uid, chat)
            else:
                await self.ask_icon(uid, chat)
        elif step in ("icon", "up_icon"):
            if not is_image:
                await self.say(chat, "שלח תמונה (JPG או PNG) לאייקון.")
                return
            if step == "up_icon":
                self.flows.pop(uid, None)
                self._upgrade(uid, chat, fl["app"], "icon", icon=data)
                return
            fl["icon"] = data
            await self.confirm(uid, chat)

    def _create(self, uid: int, chat: int, fl: dict) -> None:
        async def run():
            progress = await self._progress(chat, "⏳ מכין את האפליקציה…")
            mode = fl["mode"]
            b = await self.f.create(uid, fl["name"], mode, url=fl.get("url", ""), files=fl.get("files"),
                                    description=fl.get("desc", ""), icon=fl.get("icon"), slug=fl.get("slug", ""),
                                    private=fl.get("private"), progress=progress)
            await self._started(chat, b, progress)
        self._spawn(chat, run())

    def _upgrade(self, uid: int, chat: int, app_id: int, kind: str, **kw) -> None:
        async def run():
            progress = await self._progress(chat, f"⏳ {KIND_HE.get(kind, 'עדכון')}…")
            b = await self.f.upgrade(uid, int(app_id), kind, progress=progress, **kw)
            await self._started(chat, b, progress)
        self._spawn(chat, run())

    # ------------------------------------------------------------------ lists and screens
    async def app_list(self, uid: int, chat: int) -> None:
        apps = self.f.apps(uid)
        rows = [[_b(f"{STATUS_ICON.get(a['status'], '•')} {a['name']} · "
                    f"{'v' + a['version'] if a['version'] else 'עוד לא נבנתה'}", f"ak:app:{a['id']}")] for a in apps[:40]]
        rows.append([_b("➕ אפליקציה חדשה", "ak:new"), _b("🔄 ייבוא מ-GitHub", "ak:import")])
        await self.say(chat, f"📋 האפליקציות שלך ({len(apps)})" if apps else
                       "📋 עוד אין לך אפליקציות. אפשר ליצור חדשה, או לייבא ריפואים apk-* קיימים מ-GitHub.", rows)

    def _mini(self, app_id: int | None = None) -> list:
        if not self.hub.s.public_url:
            return []
        return [[{"text": "🖥 במיני אפליקציה", "web_app": {"url": self.hub.s.public_url + "/apk.html" +
                                                             (f"#app={app_id}" if app_id else "")}}]]

    async def app_screen(self, uid: int, chat: int, app_id: int) -> None:
        a = self.f.app(uid, app_id)
        act = self.f.active_build(a["id"])
        ver = f"v{a['version']}" if a["version"] else "עוד לא נבנתה"
        if act:
            ver += f" · ⏳ בונה עכשיו v{act['version']}"
        src = MODES_HE.get(a["mode"], a["mode"]) + (f" · {a['url']}" if a["mode"] == "url" else "")
        text = (f"📱 {a['name']}\nגרסה: {ver}\nמקור: {src}\nריפו: {a['repo']} ({'פרטי' if a['private'] else 'ציבורי'})\n"
                f"חבילה: {a['package']}")
        if a["status"] == "failed" and a["last_error"]:
            text += f"\n\n❌ הבנייה האחרונה נכשלה: {a['last_error'][:300]}"
        rows = []
        if act:
            rows.append([_b("🛑 ביטול הבנייה", f"ak:cancelb:{act['id']}")])
        rows.append([_b("✨ שדרוג לפי תיאור", f"ak:upai:{a['id']}"), _b("📦 שדרוג מ-zip", f"ak:upzip:{a['id']}")])
        if a["mode"] != "native":
            rows.append([_b("🌐 החלפת כתובת", f"ak:upurl:{a['id']}"), _b("🖼 החלפת אייקון", f"ak:upicon:{a['id']}")])
        else:
            rows.append([_b(f"☕ מעבר ל-Java {'21' if (a['java'] or '17') == '17' else '17'}", f"ak:java:{a['id']}")])
        rows.append([_b("🔁 בנייה מחדש", f"ak:rebuild:{a['id']}"), _b("📥 ה-APK האחרון", f"ak:last:{a['id']}")])
        rows.append([_b("📜 גרסאות", f"ak:vers:{a['id']}"), _b("🔑 גיבוי מפתח חתימה", f"ak:key:{a['id']}")])
        rows.append([{"text": "🔗 הריפו ב-GitHub", "url": f"https://github.com/{a['repo']}"}])
        rows.append([_b("🗑 הסרה מהרשימה", f"ak:del:{a['id']}"), _b("⬅️ לרשימה", "ak:list")])
        await self.say(chat, text, self._mini(a["id"]) + rows)

    # ------------------------------------------------------------------ buttons
    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        parts = data.split(":")
        action, arg = parts[1], (parts[2] if len(parts) > 2 else "")
        try:
            return await self._callback(uid, chat, action, arg) or ""
        except ApkError as e:
            await self.say(chat, f"❌ {e}")
            return "לא בוצע"

    async def _callback(self, uid: int, chat: int, action: str, arg: str) -> str:
        f = self.f
        fl = self.flows.get(uid)
        if action == "home":
            await self.home(uid, chat)
        elif action == "gh":
            await self.say(chat, GITHUB_HELP, [[{"text": "🔑 יצירת טוקן ב-GitHub", "url": TOKEN_URL}]])
        elif action == "ghoff":
            await self.say(chat, "לנתק את GitHub? הטוקן יימחק מהבוט. הריפואים והאפליקציות שלך ב-GitHub נשארים.",
                           [[_b("✅ כן, נתק", "ak:ghoffyes"), _b("❌ לא", "ak:home")]])
        elif action == "ghoffyes":
            f.disconnect(uid)
            await self.say(chat, "🔌 GitHub נותק.")
        elif action == "new":
            await self.start_new(uid, chat)
        elif action == "list":
            await self.app_list(uid, chat)
        elif action == "defpriv":
            f.set_private_default(uid, not f.private_default(uid))
            await self.home(uid, chat)
            return "עודכן"
        elif action == "import":
            await self.say(chat, "🔄 מחפש ב-GitHub ריפואים apk-* שנבנו כאן…")
            added = await f.import_repos(uid)
            await self.say(chat, ("✅ יובאו: " + ", ".join(added)) if added else "לא נמצאו ריפואים חדשים לייבוא.",
                           [[_b("📋 האפליקציות שלי", "ak:list")]])
        elif action == "movies":
            await self.bot_app(uid, chat, "movies")
        elif action == "botapp":
            await self.bot_app(uid, chat, arg)
        elif action == "cancel":
            self.cancel(uid)
            await self.say(chat, "בוטל.")
        elif action == "src" and fl and fl.get("step") == "source" and arg in ("url", "zip", "ai"):
            fl.update(mode=arg, step="name")
            await self.say(chat, "✏️ איך תקרא האפליקציה? (השם שמופיע מתחת לאייקון, עד 30 תווים)")
        elif action == "icon" and fl and fl.get("step") == "icon":
            fl.pop("icon", None)
            await self.confirm(uid, chat)
        elif action == "slug" and fl and fl.get("step") == "confirm":
            fl["step"] = "slug"
            await self.say(chat, f"✏️ כתוב שם לריפו באנגלית (אותיות, מספרים ומקפים). הוא יקבל את התחילית {naming.REPO_PREFIX}")
        elif action == "priv" and fl and fl.get("step") == "confirm":
            fl["private"] = not fl.get("private", f.private_default(uid))
            await self.confirm(uid, chat)
        elif action == "go" and fl and fl.get("step") == "confirm":
            self.flows.pop(uid, None)
            self._create(uid, chat, fl)
            return "מתחיל"
        elif action == "app":
            self.cancel(uid)
            await self.app_screen(uid, chat, int(arg))
        elif action in ("upai", "upzip", "upurl", "upicon"):
            a = f.app(uid, int(arg))
            step = {"upai": "up_ai", "upzip": "up_zip", "upurl": "up_url", "upicon": "up_icon"}[action]
            self.flows[uid] = {"step": step, "app": a["id"]}
            ask = {"up_ai": f"✨ מה לשנות ב-{a['name']}? כתוב בחופשיות, למשל: \"תוסיף מצב כהה וכפתור שיתוף\".",
                   "up_zip": f"📦 שלח zip עם הקוד החדש של {a['name']}. הוא יחליף את הקוד הקיים (המפתח והחבילה נשארים).",
                   "up_url": f"🌐 שלח את הכתובת החדשה של {a['name']}.",
                   "up_icon": f"🖼 שלח תמונה לאייקון החדש של {a['name']}."}[step]
            await self.say(chat, ask, [[_b("❌ ביטול", "ak:cancel")]])
        elif action in ("rebuild", "java"):
            self._upgrade(uid, chat, int(arg), action)
            return "מתחיל"
        elif action == "last":
            await f.latest(uid, int(arg))
        elif action == "vers":
            a = f.app(uid, int(arg))
            vs = await f.versions(uid, a["id"])
            if not vs:
                await self.say(chat, "עוד אין גרסאות.")
            else:
                await self.say(chat, f"📜 הגרסאות של {a['name']}:\n" + "\n".join(
                    f"• {v['tag']} · {v['date']}" for v in vs),
                    [[{"text": v["tag"], "url": v["url"]} for v in vs[i:i + 3]] for i in range(0, min(len(vs), 9), 3)])
        elif action == "key":
            name, data, cap = f.signing_backup(uid, int(arg))
            await self.tg.send_document_bytes(chat, name, data, cap)
        elif action == "del":
            a = f.app(uid, int(arg))
            await self.say(chat, f"להסיר את {a['name']} מהרשימה? הריפו ב-GitHub לא יימחק, ואפשר להחזיר אותו בייבוא.",
                           [[_b("🗑 כן, הסר", f"ak:delyes:{a['id']}"), _b("❌ לא", f"ak:app:{a['id']}")]])
        elif action == "delyes":
            name = f.remove(uid, int(arg))
            await self.say(chat, f"🗑 {name} הוסרה מהרשימה.", [[_b("📋 האפליקציות שלי", "ak:list")]])
        elif action == "cancelb":
            await f.cancel(uid, int(arg))
            if not await self.hub.cards.finish(f"apk:{arg}", "🛑 הבנייה בוטלה.", [[_b("🔁 נסה שוב", f"ak:retry:{arg}")]]):
                await self.say(chat, "🛑 הבנייה בוטלה.")
            return "בוטלה"
        elif action == "retry":
            b = await f.retry(uid, int(arg))
            await self._started(chat, b)
        elif action == "fix":
            async def run(bid=int(arg)):
                progress = await self._progress(chat, "🛠 מנסה לתקן…")
                b = await f.fix(uid, bid, progress=progress)
                await self._started(chat, b, progress)
            self._spawn(chat, run())
            return "מתקן"
        elif action == "log":
            b = f.build(uid, int(arg))
            text = b["log_tail"] or b["error"] or "אין לוג שמור."
            if len(text) > 3500:
                await self.tg.send_document_bytes(chat, f"build-{b['id']}-log.txt", text.encode("utf-8"),
                                                  "📄 החלקים החשובים מהלוג של הבנייה")
            else:
                await self.say(chat, "📄 מהלוג:\n\n" + text)
        elif action in ("src", "icon", "slug", "priv", "go"):
            await self.say(chat, "האשף כבר לא פעיל (אולי הבוט הופעל מחדש). מתחילים שוב:", [[_b("➕ אפליקציה חדשה", "ak:new")]])
        else:
            return "הפעולה לא זמינה כרגע"
        return ""
