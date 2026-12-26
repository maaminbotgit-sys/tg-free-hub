"""Updating the bot by sending it the zip of a new version (admins only).

1. The zip is checked in memory: only app/, web/, tests/ and requirements.txt are used, any path that tries to leave
   its folder rejects the whole file.
2. The files go to data/releases/<version>/ - inside the bot's own folder, nothing else on the server is touched.
3. New Python packages (if requirements.txt changed) are installed into data/releases/<version>/_deps.
4. Checks before switching: the new code is imported in a separate process, then its own tests run.
5. The bot restarts into the new version. app/boot.py gives it a trial: if it does not come up, the previous version
   starts again and the reason is reported here in Hebrew.
"""
import asyncio
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from . import boot
from .version import APP_VERSION

log = logging.getLogger("updater")

ALLOWED_TOP = ("app/", "web/", "tests/", "scripts/", "ideas_by_wave/")      # 2.29.0: scripts and the idea files too
ALLOWED_FILES = ("requirements.txt",)


def allowed(p: str) -> bool:
    """What an update from Telegram installs: the code, plus the guides in the top folder (*.md and the manual)."""
    if p.startswith(ALLOWED_TOP) or p in ALLOWED_FILES:
        return True
    return "/" not in p and p.lower().endswith((".md", ".txt")) and not p.startswith(".")
REQUIRED = ("app/version.py", "app/main.py", "app/hub.py", "app/bot.py", "app/boot.py", "app/standalone.py",
            "web/index.html")
MAX_ZIP = 20 * 2**20
MAX_TOTAL = 80 * 2**20
CHECK_MODULES = ("app.version", "app.boot", "app.hub", "app.bot", "app.standalone", "app.main")
SERVER_HINT = ("את הגרסה שמוסיפה עדכון מתוך הבוט צריך להתקין פעם אחת מהשרת "
               "(deploy/docker-update.sh). מהגרסה הבאה אפשר יהיה לעדכן מכאן.")
LAUNCHER_HINT = ("המפעיל שבשרת (מהגרסה שהותקנה מהשרת) ישן מדי: הוא היה מריץ את הקוד הישן במקום הגרסה החדשה, והבוט "
                 "היה חוזר אחורה. צריך להתקין את הגרסה הזו פעם אחת מהשרת (deploy/docker-update.sh). מאז העדכונים "
                 "מהבוט יעבדו.")
HINTS = [
    (r"No module named '([\w.]+)'", "חסרה חבילת Python בשם {0}. אם היא חדשה בגרסה הזו, צריך להוסיף אותה ל-requirements.txt."),
    (r'File "([^"]+)", line (\d+)[^\n]*\n(?:.*\n){0,3}?\s*SyntaxError', "יש שגיאת תחביר בקוד: {0}, שורה {1}."),
    (r"SyntaxError: (.+)", "יש שגיאת תחביר בקוד: {0}"),
    (r"ImportError: cannot import name '(\w+)'", "קובץ בקוד מנסה לייבא את {0}, שלא קיים בגרסה הזו."),
    (r"Address already in use", "הפורט של השרת תפוס על ידי תהליך אחר."),
    (r"sqlite3\.\w+Error: (.+)", "בעיה במסד הנתונים: {0}"),
    (r"(?:Error|Exception): (.+)", "השגיאה האחרונה בלוג: {0}"),
]


class UpdateError(Exception):
    pass


def explain(text: str) -> str:
    lines = (text or "").strip()
    for pat, he in HINTS:
        found = re.findall(pat, lines)
        if found:
            last = found[-1]
            args = [last] if isinstance(last, str) else list(last)
            return he.format(*[a.strip()[:160] for a in args])
    return ""


def code_root() -> Path:
    """The folder of the code that runs right now (the image, or an installed release)."""
    return Path(__file__).resolve().parent.parent


def _req_lines(text: str) -> set[str]:
    out = set()
    for ln in (text or "").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if ln and not ln.startswith("-"):
            out.add(re.sub(r"\s+", "", ln))
    return out


def read_update(data: bytes) -> tuple[dict[str, bytes], int]:
    """-> ({path: bytes} for the parts that are used, number of ignored files). Raises UpdateError."""
    from .apk.source import safe_path, strip_root
    if len(data) > MAX_ZIP:
        raise UpdateError("הקובץ גדול מ-20MB. טלגרם לא מאפשרת לבוט להוריד קובץ גדול יותר.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UpdateError("זה לא קובץ zip תקין.") from None
    raw: dict[str, bytes] = {}
    total = 0
    for info in z.infolist():
        if info.is_dir():
            continue
        p = safe_path(info.filename)
        if p is None:
            raise UpdateError(f"בקובץ יש נתיב לא בטוח ({info.filename[:60]}). לא התקנתי כלום.")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise UpdateError("בקובץ יש קישור (symlink). לא התקנתי כלום.")
        if "__pycache__" in p.split("/") or p.endswith(".pyc"):
            continue
        total += info.file_size
        if total > MAX_TOTAL:
            raise UpdateError("התוכן של ה-zip גדול מדי אחרי פתיחה.")
        raw[p] = z.read(info)
    files = strip_root(raw)
    from . import features
    if features.on("upload_zip_scan"):                          # wave 8: no programs hidden inside an update
        bad = [p for p in files if p.lower().endswith((".exe", ".dll", ".so", ".dylib", ".bin", ".apk", ".msi", ".bat", ".cmd", ".scr", ".jar"))]
        if bad:
            raise UpdateError("בקובץ יש קבצי הרצה שלא שייכים לבוט (" + ", ".join(b[:40] for b in bad[:3]) + "). לא התקנתי כלום.")
        for p, b in files.items():
            if p.endswith(".py") and b"\x00" in b:
                raise UpdateError(f"הקובץ {p[:60]} לא נראה כמו קוד פייתון. לא התקנתי כלום.")
    used = {p: b for p, b in files.items() if allowed(p)}
    missing = [r for r in REQUIRED if r not in used]
    if missing:
        raise UpdateError("זה לא נראה כמו zip של הבוט הזה. חסר: " + ", ".join(missing[:4]))
    return used, len(files) - len(used)


class Updater:
    check_modules = CHECK_MODULES

    def __init__(self, hub, exit_fn=None, python: str = sys.executable):
        self.hub = hub
        self.exit_fn = exit_fn or (lambda: os._exit(75))
        self.python = python
        self.pending: dict[int, dict] = {}       # uid -> {"info": dict, "at": time}
        self.busy = False
        self.exit_delay = 2.0                    # seconds: the last message is sent before the restart

    # ------------------------------------------------------------------ state
    def supported(self) -> bool:
        return os.environ.get("HUB_BOOT") == "1"

    def launcher_ok(self) -> bool:
        """The launcher is the code in the image (it runs as the container's first process and is not replaced by an
        update from the chat). Launchers from before 2.4.4 start the image's code instead of an installed version,
        so an update from the chat would always go back. Then one install from the server is needed first."""
        try:
            return "--app-dir" in (boot.ROOT / "app" / "boot.py").read_text("utf-8")
        except OSError:
            return False

    def running(self) -> str:
        return os.environ.get("HUB_CODE_VERSION") or APP_VERSION

    def baked(self) -> str:
        return boot.read_version(boot.ROOT)

    def status(self) -> dict:
        st = boot.load_state()
        rel = boot.releases_dir()
        installed = sorted((p.name for p in rel.iterdir() if p.is_dir() and boot.VERSION_RE.match(p.name)),
                           key=boot.vtuple, reverse=True) if rel.is_dir() else []
        prev = st.get("previous", "")
        from_release = bool(st.get("active")) and st.get("active") == APP_VERSION
        back = prev if prev and boot.release_ok(prev) else ("" if from_release else None)
        return {"version": APP_VERSION, "supported": self.supported(), "baked": self.baked(),
                "from_release": from_release, "installed": installed, "can_go_back": back is not None,
                "back_to": (back or self.baked()) if back is not None else "", "failed": st.get("failed")}

    # ------------------------------------------------------------------ inspect a zip
    def inspect(self, data: bytes) -> dict:
        files, ignored = read_update(data)
        m = re.search(rb'APP_VERSION\s*=\s*"([^"]+)"', files["app/version.py"])
        v = m.group(1).decode() if m else ""
        if not boot.VERSION_RE.match(v):
            raise UpdateError("לא מצאתי מספר גרסה תקין ב-app/version.py.")
        cur = APP_VERSION
        direction = "newer" if boot.vtuple(v) > boot.vtuple(cur) else "same" if v == cur else "older"
        try:
            have = (code_root() / "requirements.txt").read_text("utf-8")
        except OSError:
            have = ""
        new_reqs = sorted(_req_lines(files.get("requirements.txt", b"").decode("utf-8", "replace")) - _req_lines(have))
        return {"version": v, "current": cur, "direction": direction, "files": len(files), "ignored": ignored,
                "new_reqs": new_reqs, "tests": any(p.startswith("tests/") for p in files), "data": files,
                "raw": data}

    # ------------------------------------------------------------------ install
    def _write(self, stage: Path, files: dict[str, bytes]) -> None:
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)
        base = stage.resolve()
        for p, body in files.items():
            dest = (stage / p).resolve()
            if base not in dest.parents:
                raise UpdateError("נתיב לא בטוח בקובץ. לא התקנתי כלום.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        if (stage / "tests").is_dir() and not (stage / "tests" / "__init__.py").exists():
            (stage / "tests" / "__init__.py").write_text("")          # unittest discovery needs a package

    def _run(self, args: list[str], cwd: Path, timeout: int, env=None) -> tuple[int, str]:
        try:
            r = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                               env=dict(os.environ, **(env or {})), errors="replace")
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired as e:
            return 124, f"timeout after {timeout}s\n{(e.stdout or '')}"

    def check_import(self, stage: Path) -> tuple[bool, str]:
        paths = [str(stage)] + ([str(stage / "_deps")] if (stage / "_deps").is_dir() else [])
        code = (f"import sys, importlib; sys.path[:0] = {paths!r}\n"
                f"for m in {list(self.check_modules)!r}: importlib.import_module(m)\n"
                "import app.version; print('VERSION', app.version.APP_VERSION)")
        rc, out = self._run([self.python, "-c", code], boot.ROOT, 180, {"HUB_DISABLE_TTS": "1"})
        return rc == 0, out

    def run_tests(self, stage: Path) -> tuple[bool, str]:
        env = {"HUB_DISABLE_TTS": "1"}
        if (stage / "_deps").is_dir():
            env["PYTHONPATH"] = str(stage / "_deps")
        rc, out = self._run([self.python, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py"],
                            stage, 900, env)          # 2.47.2: was 600 (the tests now also run in parallel)
        return rc == 0, out

    async def dry_run(self, info: dict, progress=None) -> dict:
        """dry_run_updates: unpack into a test folder, check that it loads and run its tests - and install nothing."""
        say = progress or (lambda _t: asyncio.sleep(0))
        if self.busy:
            raise UpdateError("כבר מתקין עדכון. חכה שיסתיים.")
        self.busy = True
        stage = boot.releases_dir() / f"{info['version']}.check"
        try:
            await say("📂 פורס לתיקיית בדיקה…")
            await asyncio.to_thread(self._write, stage, info["data"])
            await say("🧪 בודק שהקוד נטען…")
            ok, out = await asyncio.to_thread(self.check_import, stage)
            res = {"loads": ok, "load_output": "" if ok else (explain(out) or out.strip()[-500:]), "tests": None, "summary": ""}
            res["manifest"] = _manifest_problems(stage)
            if ok and info["tests"]:
                await say("🧪 מריץ את הבדיקות (עד כמה דקות)…")
                tok, tout = await asyncio.to_thread(self.run_tests, stage)
                res.update(tests=tok, summary=_test_summary(tout), output=tout.strip()[-900:] if not tok else "")
            return res
        finally:
            shutil.rmtree(stage, ignore_errors=True)
            self.busy = False

    async def install(self, chat: int, data: bytes | None = None, info: dict | None = None, progress=None,
                      force: bool = False) -> dict:
        """-> {"ok": True} (the bot restarts in a moment) or {"tests_failed": True, "output": ...}. Raises UpdateError."""
        if not self.supported():
            raise UpdateError(SERVER_HINT)
        if not self.launcher_ok():
            raise UpdateError(LAUNCHER_HINT)
        if self.busy:
            raise UpdateError("כבר מתקין עדכון. חכה שיסתיים.")
        from . import features
        if force and features.on("auto_tests_on_update"):          # wave 8: with tests that fail there is no "install anyway"
            raise UpdateError("הבדיקות של הגרסה נכשלו, ובמצב 'בדיקות לפני עדכון' אי אפשר להתקין בכל זאת. "
                              "כדי לעקוף: כבו את auto_tests_on_update בלשונית התכונות.")
        say = progress or (lambda _t: asyncio.sleep(0))
        info = info or self.inspect(data or b"")
        v = info["version"]
        if boot.vtuple(v) < boot.vtuple(self.baked()):
            raise UpdateError(f"הגרסה בזיפ ({v}) ישנה מהגרסה שמותקנת בשרת ({self.baked()}). אי אפשר לחזור אליה מכאן.")
        self.busy = True
        try:
            stage = boot.releases_dir() / f"{v}.new"
            await say("📂 פורס את הקבצים לתיקייה של הבוט…")
            await asyncio.to_thread(self._write, stage, info["data"])
            if info.get("raw"):                    # the whole zip: the code backup on GitHub reads it from here
                (stage / "source.zip").write_bytes(info["raw"])
            if info["new_reqs"]:
                await say("📦 מתקין חבילות חדשות: " + ", ".join(info["new_reqs"][:6]) + "…")
                rc, out = await asyncio.to_thread(
                    self._run, [self.python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                "--target", str(stage / "_deps"), *info["new_reqs"]], boot.ROOT, 900)
                if rc != 0:
                    shutil.rmtree(stage, ignore_errors=True)
                    raise UpdateError("לא הצלחתי להתקין את החבילות החדשות של הגרסה. העדכון בוטל והבוט ממשיך כרגיל.\n"
                                      + out.strip()[-500:])
            await say("🧪 בודק שהקוד החדש נטען…")
            ok, out = await asyncio.to_thread(self.check_import, stage)
            if not ok:
                shutil.rmtree(stage, ignore_errors=True)
                why = explain(out)
                raise UpdateError("הגרסה החדשה לא נטענת, אז לא התקנתי אותה. הבוט ממשיך בגרסה הנוכחית.\n"
                                  + (f"הסיבה: {why}\n" if why else "") + "\n" + out.strip()[-700:])
            bad = _manifest_problems(stage)
            if bad:                                  # adv_dev_schema_validate: a broken manifest does not go up
                shutil.rmtree(stage, ignore_errors=True)
                raise UpdateError("קובץ התכונות (features_manifest.json) בגרסה לא תקין, אז לא התקנתי אותה:\n" + "\n".join(bad[:6]))
            if info["tests"] and not force:
                await say("🧪 מריץ את הבדיקות של הגרסה החדשה (עד כמה דקות)…")
                ok, out = await asyncio.to_thread(self.run_tests, stage)
                if not ok:
                    return {"tests_failed": True, "output": out.strip()[-1500:], "summary": _test_summary(out)}
            final = boot.releases_dir() / v
            if final.exists():
                shutil.rmtree(final)
            os.replace(stage, final)
            self.activate(v, chat)
            await say(f"🔄 עובר לגרסה {v}. אחזור תוך כחצי דקה.")
            asyncio.get_running_loop().call_later(self.exit_delay, self.exit_fn)
            return {"ok": True, "version": v}
        finally:
            self.busy = False

    def activate(self, v: str, chat: int) -> None:
        st = boot.load_state()
        running_release = st.get("active", "") if st.get("active") == APP_VERSION else ""
        st.update(previous=running_release if running_release != v else st.get("previous", ""), active=v, trial=v,
                  announce=v, chat=chat)
        if st.get("failed"):
            st["failed"]["reported"] = True
        boot.save_state(st)
        self.cleanup(keep={v, st.get("previous", "")})

    def rollback(self, chat: int) -> str:
        if not self.supported():
            raise UpdateError(SERVER_HINT)
        s = self.status()
        if not s["can_go_back"]:
            raise UpdateError("אין גרסה קודמת לחזור אליה.")
        st = boot.load_state()
        target = s["back_to"] if (st.get("previous") and boot.release_ok(st.get("previous"))) else ""
        st.update(active=target, trial=target, announce=target or self.baked(), chat=chat, previous="")
        boot.save_state(st)
        asyncio.get_running_loop().call_later(self.exit_delay, self.exit_fn)
        return target or self.baked()

    def cleanup(self, keep: set[str], newest: int = 3) -> None:
        rel = boot.releases_dir()
        if not rel.is_dir():
            return
        vs = sorted((p.name for p in rel.iterdir() if p.is_dir() and boot.VERSION_RE.match(p.name)),
                    key=boot.vtuple, reverse=True)
        for v in vs[newest:]:
            if v not in keep:
                shutil.rmtree(rel / v, ignore_errors=True)

    # ------------------------------------------------------------------ after a restart
    async def report_on_start(self, wait: float = 5.0, rounds: int = 60) -> None:
        """Tell the admin why a version did not come up, or that the update worked (once it passed its trial)."""
        for stray in boot.stray_copies():          # 2.4.5 wrote updates into releases/<v>/data by mistake
            shutil.rmtree(stray, ignore_errors=True)
        st = boot.load_state()
        f = st.get("failed")
        if f and not f.get("reported"):
            why = explain(f.get("log", "")) or ""
            tail = "\n".join((f.get("log") or "").strip().splitlines()[-12:])
            text = (f"❌ הגרסה {f.get('version')} לא עלתה, אז חזרתי לבד לגרסה {f.get('back_to') or APP_VERSION}.\n"
                    f"מה קרה: {f.get('reason', '')}" + (f"\nהסיבה: {why}" if why else "") +
                    (f"\n\nסוף הלוג של הגרסה שנכשלה:\n{tail[-1500:]}" if tail else ""))
            await self._tell(st.get("chat"), text)
            st["failed"]["reported"] = True
            boot.save_state(st)
        for _ in range(rounds):
            st = boot.load_state()
            v = st.get("announce")
            if not v or v != APP_VERSION:
                return
            from_image = not st.get("active")
            if st.get("trial") != v and (v in (st.get("confirmed") or {}) or from_image):
                st.pop("announce", None)
                boot.save_state(st)
                await self._tell(st.get("chat"), f"✅ הבוט עודכן לגרסה {v} ועובד. אם משהו לא תקין: /update ← חזרה לגרסה הקודמת.")
                return
            await asyncio.sleep(wait)

    async def _tell(self, chat, text: str) -> None:
        try:
            if chat:
                await self.hub.tg.send_message(int(chat), text)
            else:
                await self.hub.notify_admins(text)
        except Exception as e:  # noqa: BLE001
            log.warning("update report failed: %s", e)


def _manifest_problems(stage: Path) -> list[str]:
    from . import features
    p = Path(stage) / "app" / "registry" / "features_manifest.json"
    if not features.on("adv_dev_schema_validate") or not p.exists():
        return []
    from .adv_schema import SCHEMAS, check
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"JSON לא תקין: {e}"]
    return check(SCHEMAS["manifest"], data)


def _test_summary(out: str) -> str:
    m = re.search(r"Ran (\d+) tests?.*?\n\s*\n?(FAILED \([^)]*\)|OK)", out or "", re.S)
    fails = re.findall(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)", out or "", re.M)
    s = f"{m.group(1)} בדיקות, {m.group(2)}" if m else ""
    if fails:
        s += "\nנכשלו: " + ", ".join(f"{a} ({b.rsplit('.', 1)[-1]})" for a, b in fails[:6])
    return s.strip()
