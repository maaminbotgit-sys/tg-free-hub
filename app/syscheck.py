"""/selftest: a real check of the three mechanisms that were never run on the server yet.

1. Update from inside the bot: is the launcher running, can it write its folder, are pip and disk space there.
   A dry run installs the running code into a side folder, loads it and runs its tests, without switching
   (the real test is the next version you send to the bot).
2. APK factory: the GitHub token, its permissions and the last build. The real test is one tap:
   building the movies app.
3. Code backup on GitHub: saves the code now and reads it back from GitHub to confirm."""
import asyncio
import io
import logging
import os
import shutil
import time
import zipfile

from . import boot
from .apk.github import GitHub, GitHubError
from .telegram import TGError
from .updater import UpdateError, code_root
from .version import APP_VERSION

log = logging.getLogger("selftest")
OK, WARN, BAD, RUN = "✅", "🟡", "🔴", "⏳"


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def code_zip(root=None) -> bytes:
    """The running code as an update zip (app/, web/, tests/, requirements.txt), for the dry run."""
    root = root or code_root()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for top in ("app", "web", "tests"):
            base = root / top
            if not base.is_dir():
                continue
            for dirpath, dirnames, names in os.walk(base):
                dirnames[:] = [d for d in dirnames if d != "__pycache__"]
                for n in names:
                    p = os.path.join(dirpath, n)
                    if n.endswith((".pyc", ".pyo")) or os.path.islink(p):
                        continue
                    z.write(p, os.path.relpath(p, root))
        req = root / "requirements.txt"
        if req.exists():
            z.write(req, "requirements.txt")
    return buf.getvalue()


def source_root():
    """The running code with its tests. The Docker image keeps app/ and web/ in /srv and the whole source, tests
    included, in /srv/_source; an installed update has its tests in its own folder."""
    root = code_root()
    if (root / "tests").is_dir():
        return root
    src = boot.ROOT / "_source"
    if (src / "tests").is_dir() and boot.read_version(src) == APP_VERSION:
        return src
    return root


class SelfTest:
    def __init__(self, hub):
        self.hub = hub
        self.busy = False
        self.root = None                 # tests: build the dry-run zip from another folder

    # ------------------------------------------------------------------ 1. update from the bot
    async def update_checks(self) -> list[tuple[str, str]]:
        up = self.hub.updater
        out: list[tuple[str, str]] = []
        if up.supported() and not up.launcher_ok():
            out.append((BAD, "המפעיל שבשרת ישן מדי: עדכון מהבוט היה מריץ את הקוד הישן וחוזר אחורה. צריך להתקין "
                             "פעם אחת מהשרת (deploy/docker-update.sh), ומאז העדכונים מהבוט יעבדו"))
        elif up.supported():
            out.append((OK, "הבוט רץ דרך המפעיל, אז אפשר לעדכן אותו מתוך הבוט"))
        else:
            out.append((BAD, "הבוט לא רץ דרך המפעיל, ולכן עדכון מתוך הבוט לא יעבוד. צריך להתקין פעם אחת "
                             "מהשרת (deploy/docker-update.sh), ומאז העדכונים יכולים להגיע מהבוט"))
        rel = boot.releases_dir()
        try:
            rel.mkdir(parents=True, exist_ok=True)
            probe = rel / ".write-test"
            probe.write_text("ok")
            probe.unlink()
            out.append((OK, "התיקייה של הגרסאות (בתוך התיקייה של הבוט) ניתנת לכתיבה"))
        except OSError as e:
            out.append((BAD, f"אי אפשר לכתוב לתיקייה של הגרסאות: {e.strerror or e}"))
        try:
            free = shutil.disk_usage(rel if rel.exists() else rel.parent).free
            out.append((OK if free > 300 * 2**20 else WARN, f"מקום פנוי בדיסק: {free / 2**30:.1f}GB"
                        + ("" if free > 300 * 2**20 else " (מעט: עדכון צריך בערך 100MB)")))
        except OSError:
            pass
        rc, txt = await asyncio.to_thread(up._run, [up.python, "-m", "pip", "--version"], boot.ROOT, 60)
        out.append((OK, "pip זמין (להתקנת חבילות חדשות של גרסה)") if rc == 0 else
                   (WARN, "pip לא זמין: עדכון שמוסיף חבילות Python חדשות לא יוכל להתקין אותן"))
        st = up.status()
        if st["can_go_back"]:
            out.append((OK, f"אם גרסה חדשה לא תעלה, הבוט יחזור לבד ל-{st['back_to']}"))
        f = st.get("failed")
        if f:
            out.append((WARN, f"בפעם האחרונה הגרסה {f.get('version')} לא עלתה: {f.get('reason', '')[:120]}"))
        out.append((OK, f"גרסה פעילה: {APP_VERSION}" + (" (מותקנת מהבוט)" if st["from_release"] else " (מהשרת)")))
        out.append(self.temp_line())
        return out

    def temp_line(self) -> tuple[str, str]:
        """Files of downloads / conversions left on the server (should be none: each is deleted after sending)."""
        from . import tmpclean
        try:
            n, size = tmpclean.usage(self.hub.s)
        except OSError:
            return (WARN, "לא הצלחתי לבדוק את תיקיית העבודה")
        if not n:
            return (OK, "קבצים זמניים בשרת: אין. כל קובץ נמחק מיד אחרי השליחה")
        busy = any(j.status == "running" for j in getattr(getattr(self.hub, "jobs", None), "items", {}).values()) \
            or bool(self.hub.music._fetching)
        if busy:
            return (OK, f"הורדה רצה עכשיו ({size / 2**20:.1f}MB). הקובץ יימחק כשהיא תסתיים")
        return (WARN, f"נשארו {n} קבצים זמניים ({size / 2**20:.1f}MB), כנראה מהפעלה קודמת. הם יימחקו לבד תוך שעה")

    async def dry_run(self, progress=None) -> tuple[bool, str]:
        """Install the running code into a side folder, load it and run its tests. Nothing is switched."""
        say = progress or (lambda _t: asyncio.sleep(0))
        up = self.hub.updater
        if up.busy:
            return False, "כבר מותקן עדכון עכשיו. נסו שוב אחרי שיסתיים."
        stage = boot.releases_dir() / "_selftest"
        try:
            await say("📦 אורז את הקוד שרץ עכשיו…")
            data = await asyncio.to_thread(code_zip, self.root or source_root())
            info = up.inspect(data)
            await say("📂 פורס לתיקייה צדדית…")
            await asyncio.to_thread(up._write, stage, info["data"])
            await say("🧪 בודק שהקוד נטען בתהליך נפרד…")
            ok, out = await asyncio.to_thread(up.check_import, stage)
            if not ok:
                return False, "הקוד לא נטען בתהליך נפרד, אז עדכון היה נעצר כאן:\n" + out.strip()[-600:]
            if not info["tests"]:
                return True, "הקוד נטען בתהליך נפרד. בהתקנה הזו אין קובצי בדיקות, אז רק הטעינה נבדקה."
            await say("🧪 מריץ את כל הבדיקות (עד כמה דקות)…")
            t0 = time.time()
            ok, out = await asyncio.to_thread(up.run_tests, stage)
            from .updater import _test_summary
            summ = _test_summary(out) or ""
            if not ok:
                return False, ("חלק מהבדיקות נכשלו בשרת. בעדכון אמיתי תתבקשו לאשר בכל זאת או לבטל.\n" + summ +
                               "\n\n" + out.strip()[-900:])
            return True, f"הקוד נטען והבדיקות עברו ({summ}, {int(time.time() - t0)} שניות). עדכון אמיתי עובר באותו מסלול."
        except UpdateError as e:
            return False, str(e)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    # ------------------------------------------------------------------ 2. APK factory
    async def apk_checks(self, uid: int) -> list[tuple[str, str]]:
        f = self.hub.apk
        out: list[tuple[str, str]] = []
        token = f.token(uid)
        if not token:
            return [(BAD, "GitHub לא מחובר. /github והטוקן (ההודעה נמחקת מיד)")]
        gh = GitHub(token, getattr(f, "_http", None))
        try:
            me = await gh.me()
            out.append((OK, f"הטוקן תקף: @{me.get('login', '')}"))
        except GitHubError as e:
            return [(BAD, e.he)]
        scopes = await gh.scopes()
        if scopes is None:
            out.append((WARN, "טוקן fine-grained: את ההרשאות אפשר לבדוק רק בבנייה עצמה"))
        else:
            missing = [x for x in ("repo", "workflow") if x not in scopes]
            out.append((BAD, "לטוקן חסרות הרשאות: " + ", ".join(missing) + ". צרו טוקן חדש עם repo ו-workflow")
                       if missing else (OK, "לטוקן יש את ההרשאות repo ו-workflow"))
        last = self.hub.db.one("SELECT b.*, a.name FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id WHERE a.user_id=? "
                               "ORDER BY b.id DESC LIMIT 1", (uid,))
        good = self.hub.db.one("SELECT b.*, a.name FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id WHERE a.user_id=? "
                               "AND b.status='ok' ORDER BY b.id DESC LIMIT 1", (uid,))
        if good:
            out.append((OK, f"בנייה אמיתית כבר הצליחה: {good['name']} v{good['version']}"))
        if last and last["status"] in ("queued", "running"):
            out.append((RUN, f"בנייה רצה עכשיו: {last['name']} v{last['version']}"))
        elif last and last["status"] == "failed" and (not good or last["id"] > good["id"]):
            out.append((BAD, f"הבנייה האחרונה נכשלה ({last['name']} v{last['version']}): {last['error'][:150]}"))
        elif not good:
            out.append((WARN, "עוד לא הייתה בנייה אמיתית. הבדיקה האמיתית: בניית אפליקציית הסרטים (כפתור למטה)"))
        return out

    # ------------------------------------------------------------------ 3. code backup
    async def code_backup(self) -> list[tuple[str, str]]:
        ss = self.hub.selfsync
        if not ss.token():
            return [(BAD, "לא מחובר חשבון GitHub לגיבוי הקוד. /coderepo ואחריו טוקן (של החשבון השני, הרשאת repo)")]
        from .selfsync import SyncError
        try:
            r = await ss.push()
        except SyncError as e:
            return [(BAD, f"השמירה נכשלה: {e}")]
        out = [(OK, f"הקוד נשמר: {r['repo']} ({r['files']} קבצים, {r['changed']} השתנו)")]
        try:
            gh = GitHub(ss.token(), getattr(ss, "_http", None))
            repo = await gh.repo(r["repo"])
            head = await gh.head(r["repo"], (repo or {}).get("default_branch") or "main")
            tagged = await gh.release(r["repo"], f"v{APP_VERSION}")
            if head.startswith(r["sha"]):
                out.append((OK, f"אומת מול GitHub: הקומיט האחרון הוא {r['sha']}" + (f", ויש release v{APP_VERSION}" if tagged else "")))
            else:
                out.append((WARN, "הקוד נשמר, אבל הקומיט האחרון ב-GitHub שונה (מישהו דחף אחרי)"))
        except GitHubError as e:
            out.append((WARN, f"הקוד נשמר, אבל לא הצלחתי לקרוא אותו בחזרה: {e.he}"))
        out.append((OK, r["url"]))
        return out


class SelfTestUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.t = SelfTest(hub)

    @staticmethod
    def render(sections: list[tuple[str, list[tuple[str, str]] | None]]) -> str:
        lines = ["🧪 בדיקה אמיתית של שלושת המנגנונים", ""]
        for title, items in sections:
            lines.append(title)
            if items is None:
                lines.append(f"{RUN} בודק…")
            else:
                lines += [f"{i} {t}" for i, t in items]
            lines.append("")
        return "\n".join(lines).strip()

    def rows(self) -> list:
        rows = [[_b("🧪 ניסוי יבש של עדכון (דקה-שתיים)", "st:dry")]]
        if self.hub.s.public_url.startswith("https://"):
            rows.append([_b("🎬 בדיקת APK אמיתית: אפליקציית הסרטים והמוזיקה", "ak:movies")])
        rows.append([_b("🔄 להריץ שוב", "st:run")])
        return rows

    async def _edit(self, chat: int, mid: int | None, text: str, rows=None) -> int | None:
        kb = {"inline_keyboard": rows} if rows else None
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text,
                                       **({"reply_markup": kb} if kb else {}))
                return mid
            except TGError:
                pass
        m = await self.hub.tg.send_message(chat, text, **({"reply_markup": kb} if kb else {}))
        return (m or {}).get("message_id")

    async def run(self, uid: int, chat: int) -> None:
        if self.t.busy:
            await self.bot._send(chat, "הבדיקה כבר רצה. חכו שתסתיים.")
            return
        self.t.busy = True
        try:
            sec = [["1️⃣ עדכון מתוך הבוט", None], ["2️⃣ מפעל ה-APK", None], ["3️⃣ גיבוי הקוד ב-GitHub", None]]
            mid = await self._edit(chat, None, self.render(sec))
            for i, coro in enumerate((self.t.update_checks(), self.t.apk_checks(uid), self.t.code_backup())):
                try:
                    sec[i][1] = await coro
                except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
                    log.exception("selftest part crashed")
                    sec[i][1] = [(BAD, f"הבדיקה עצמה נכשלה: {type(e).__name__}")]
                mid = await self._edit(chat, mid, self.render(sec), self.rows() if i == 2 else None)
        finally:
            self.t.busy = False

    async def dry(self, uid: int, chat: int) -> None:
        mid = await self._edit(chat, None, "🧪 ניסוי יבש של עדכון: מתחיל…")

        async def progress(text: str):
            nonlocal mid
            mid = await self._edit(chat, mid, "🧪 ניסוי יבש של עדכון\n" + text)
        ok, text = await self.t.dry_run(progress)
        await self._edit(chat, mid, ("✅ ניסוי יבש עבר\n" if ok else "🔴 ניסוי יבש נכשל\n") + text +
                         "\n\nשום דבר לא הוחלף: הבוט ממשיך בגרסה הנוכחית. הבדיקה האמיתית: לשלוח לבוט את הזיפ של הגרסה הבאה.")

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        act = data.split(":", 1)[1] if ":" in data else ""
        if act == "run":
            asyncio.create_task(self._guard(chat, self.run(uid, chat)))
            return "מריץ"
        if act == "dry":
            asyncio.create_task(self._guard(chat, self.dry(uid, chat)))
            return "מתחיל"
        return ""

    async def _guard(self, chat: int, coro) -> None:
        try:
            await coro
        except Exception as e:  # noqa: BLE001
            log.exception("selftest crashed")
            try:
                await self.bot._send(chat, "❌ הבדיקה נכשלה בגלל שגיאה פנימית. הדיווח נשלח למנהל.")
                await self.hub.monitor.report(e, "בדיקה אמיתית (/selftest)")
            except Exception:  # noqa: BLE001
                pass
