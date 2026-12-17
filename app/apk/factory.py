"""APK factory: builds Android apps on the user's own GitHub account, from a website, a zip or a description.

New app  -> a new private repo apk-<name>, a signing key (kept forever), a commit, a build on GitHub Actions.
Upgrade  -> the same repo: the change is committed, the version goes up by one, the new APK is signed with the same
            key so it installs over the old one.
The bot never runs any of the app's code: GitHub's machines build it. The token and keys are stored encrypted.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlparse

from ..ai.router import AllProvidersFailed
from ..security import decrypt, encrypt
from . import ai as A
from . import keystore, naming, template
from .github import GitHub, GitHubError
from .source import SourceError, detect, is_text, read_zip

log = logging.getLogger("apk")

TOKEN_META = "gh_token:{}"
LOGIN_META = "gh_login:{}"
PRIVATE_META = "apk_private:{}"
BOT_UPLOAD_LIMIT = 49 * 2**20
MODES_HE = {"url": "אתר", "web": "קובץ zip (אתר)", "ai": "תיאור (AI)", "native": "פרויקט אנדרואיד"}
KIND_HE = {"create": "יצירה", "ai": "שדרוג לפי תיאור", "zip": "שדרוג מ-zip", "url": "החלפת כתובת",
           "icon": "החלפת אייקון", "rebuild": "בנייה מחדש", "fix": "תיקון אוטומטי", "java": "החלפת Java"}
STEP_HE = {
    "Signing key": "מפתח החתימה בריפו חסר או לא תקין.",
    "Capacitor project": "הכנת פרויקט האנדרואיד (npm ו-Capacitor) נכשלה.",
    "Gradle (project without wrapper)": "התקנת Gradle נכשלה.",
    "Build": "הידור האפליקציה נכשל.",
    "Sign check": "הבנייה לא יצרה קובץ APK חתום.",
    "Release": "העלאת ה-APK לגרסה ב-GitHub נכשלה.",
    "Read app.json": "קובץ ההגדרות app.json בריפו פגום.",
}
HINTS = [
    (r"##\[error\][^\n]*ANDROID_KEYSTORE secret is missing", "סודות מפתח החתימה נמחקו מהריפו. בלעדיהם אי אפשר לחתום. "
                                                             "אם שמרת גיבוי של המפתח אפשר להחזיר אותו, אחרת צריך אפליקציה חדשה."),
    (r"ETARGET|notarget|No matching version found", "רכיב של Capacitor התבקש בגרסה שלא קיימת ב-npm. זו תקלה בתבנית של הבוט, "
                                                    "לא בקוד של האפליקציה: אחרי עדכון הבוט לחיצה על 'נסה שוב' מתקנת."),
    (r"password was incorrect|Keystore was tampered", "הסיסמה של מפתח החתימה לא תואמת לסודות בריפו."),
    (r"Unsupported class file major version|invalid source release|requires Java \d+|JAVA_HOME is set to an invalid",
     "גרסת Java לא מתאימה לפרויקט. נסה את הכפתור להחלפת Java ואז בנייה מחדש."),
    (r"npm ERR!|npm error", "התקנת רכיבי Capacitor מ-npm נכשלה. בדרך כלל זו תקלה זמנית: נסה שוב."),
    (r"Could not resolve|Could not GET|Connection (timed out|reset)|Read timed out|503 Service",
     "הורדת ספריות נכשלה בגלל תקלת רשת ב-GitHub. בדרך כלל 'נסה שוב' פותר."),
    (r"AAPT: error|Android resource linking failed|resource .* not found", "יש שגיאה בקובצי המשאבים (XML, אייקונים)."),
    (r"error: cannot find symbol|Compilation failed|e: file:|Unresolved reference|error: package .* does not exist",
     "יש שגיאה בקוד של האפליקציה. התיקון האוטומטי יכול לנסות לסדר את זה."),
    (r"The build finished without an APK", "הבנייה הסתיימה בלי קובץ APK (אולי זה פרויקט של ספרייה ולא של אפליקציה)."),
    (r"settings\.gradle|Project directory .* is not part of the build", "מבנה הפרויקט לא תקין (settings.gradle)."),
]


class ApkError(Exception):
    pass


def human_size(n: int) -> str:
    return f"{n / 2**20:.1f}MB" if n >= 2**20 else f"{max(1, n // 1024)}KB"


def excerpt(log_text: str, limit: int = 8000) -> str:
    lines = [re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s?", "", ln) for ln in (log_text or "").splitlines()]
    keep: set[int] = set()
    for i, ln in enumerate(lines):
        if re.search(r"##\[error\]|::error|error:|FAILURE|What went wrong|BUILD FAILED|npm ERR|^e: |Exception", ln, re.I):
            keep.update(range(max(0, i - 3), min(len(lines), i + 10)))
    picked = [lines[i] for i in sorted(keep)] if keep else lines[-80:]
    return "\n".join(picked)[-limit:]


def hint(text: str) -> str:
    # GitHub prints each step's script before running it (lines marked [36;1m): an `echo "...error..."` there is
    # only the script's text, not something that happened
    real = "\n".join(ln for ln in (text or "").splitlines() if "[36;1m" not in ln)
    for pat, he in HINTS:
        if re.search(pat, real, re.I | re.M):
            return he
    return ""


def check_url(url: str) -> str:
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname or " " in url:
        raise ApkError("זו לא כתובת אתר תקינה. שלח למשל: https://example.com")
    return url


class MiniAppMixin:
    """What the Mini App (web/apk.html) needs on top of the chat flow."""

    # ------------------------------------------------------------------ uploads (zip / picture) and long tasks
    def put_upload(self, uid: int, data: bytes) -> str:
        now = time.time()
        for k in [k for k, v in self.uploads.items() if now - v["at"] > 3600 or v["uid"] == uid and len(self.uploads) > 50]:
            self.uploads.pop(k, None)
        key = secrets.token_urlsafe(9)
        self.uploads[key] = {"uid": uid, "data": data, "at": now}
        return key

    def get_upload(self, uid: int, key: str) -> bytes | None:
        u = self.uploads.get(key or "")
        return u["data"] if u and u["uid"] == uid else None

    def start_task(self, uid: int, kind: str, make) -> str:
        """make(progress) -> coroutine returning a build row. Runs in the background; the page polls task()."""
        now = time.time()
        for k in [k for k, t in self.tasks.items() if now - t["at"] > 3 * 3600]:
            self.tasks.pop(k, None)
        tid = secrets.token_urlsafe(8)
        t = {"uid": uid, "kind": kind, "status": "running", "text": "מתחיל…", "app_id": 0, "build_id": 0,
             "error": "", "at": now}
        self.tasks[tid] = t

        async def progress(text: str):
            t["text"] = text

        async def runner():
            try:
                b = await make(progress)
                t.update(status="done", app_id=b["app_id"], build_id=b["id"], text=f"הבנייה של v{b['version']} התחילה")
            except ApkError as e:
                t.update(status="error", error=str(e))
            except GitHubError as e:
                t.update(status="error", error=e.he)
            except Exception as e:  # noqa: BLE001
                log.exception("apk task crashed")
                t.update(status="error", error="שגיאה פנימית. הדיווח נשלח למנהל.")
                try:
                    await self.hub.monitor.report(e, "מפעל APK (מיני אפליקציה)")
                except Exception:  # noqa: BLE001
                    pass
        t["task"] = asyncio.create_task(runner())
        return tid

    def task(self, uid: int, tid: str) -> dict:
        t = self.tasks.get(tid)
        if not t or t["uid"] != uid:
            raise ApkError("המשימה לא נמצאה.")
        return {k: t[k] for k in ("kind", "status", "text", "app_id", "build_id", "error")}

    # ------------------------------------------------------------------ views
    @staticmethod
    def app_view(r) -> dict:
        return {"id": r["id"], "name": r["name"], "repo": r["repo"], "slug": r["slug"], "package": r["package"],
                "mode": r["mode"], "mode_he": MODES_HE.get(r["mode"], r["mode"]), "url": r["url"], "color": r["color"],
                "java": r["java"] or ("17" if r["mode"] == "native" else ""), "version": r["version"],
                "pending": r["pending"], "status": r["status"], "error": r["last_error"], "private": bool(r["private"]),
                "icon": ("data:image/png;base64," + r["icon"]) if r["icon"] else "", "updated": int(r["updated"]),
                "has_key": bool(r["keystore_enc"])}

    @staticmethod
    def build_view(b) -> dict:
        return {"id": b["id"], "version": b["version"], "kind": b["kind"], "kind_he": KIND_HE.get(b["kind"], b["kind"]),
                "note": b["note"], "status": b["status"], "error": b["error"], "run_url": b["run_url"],
                "apk_url": b["apk_url"], "size": b["size"], "created": int(b["created"]), "finished": int(b["finished"])}

    async def live_steps(self, uid: int, b) -> list[dict]:
        """The steps of a running build (from GitHub), cached for 8 seconds."""
        if b["status"] not in ("queued", "running") or not b["run_id"]:
            return []
        cached = self._live.get(b["id"])
        if cached and time.time() - cached[0] < 8:
            return cached[1]
        row = self.db.one("SELECT repo FROM apk_apps WHERE id=?", (b["app_id"],))
        steps = []
        try:
            for j in await self.gh(uid).jobs(row["repo"], b["run_id"]):
                for s in j.get("steps", []):
                    name = s.get("name", "")
                    if name.startswith(("Set up job", "Post ", "Complete job")):
                        continue
                    steps.append({"name": STEP_LABEL.get(name, name), "status": s.get("status", ""),
                                  "conclusion": s.get("conclusion") or ""})
        except (GitHubError, ApkError):
            pass
        self._live[b["id"]] = (time.time(), steps)
        return steps

    async def detail(self, uid: int, app_id: int) -> dict:
        r = self.app(uid, app_id)
        builds = self.builds(r["id"], 12)
        act = next((b for b in builds if b["status"] in ("queued", "running")), None)
        return {"app": self.app_view(r), "builds": [self.build_view(b) for b in builds],
                "active": dict(self.build_view(act), steps=await self.live_steps(uid, act)) if act else None,
                "busy": r["id"] in self._busy}

    # ------------------------------------------------------------------ downloads without a login header
    def dl_sig(self, build_id: int, exp: int) -> str:
        msg = f"apk-dl:{build_id}:{exp}".encode()
        return hmac.new(self.hub.s.secret_key.encode(), msg, hashlib.sha256).hexdigest()[:32]

    def dl_link(self, uid: int, build_id: int) -> dict:
        b = self.build(uid, build_id)
        if b["status"] != "ok" or not b["asset_id"]:
            raise ApkError("לבנייה הזו אין קובץ APK.")
        exp = int(time.time()) + 900
        name = self.db.one("SELECT name FROM apk_apps WHERE id=?", (b["app_id"],))["name"]
        return {"path": f"/api/apk/dl/{b['id']}?e={exp}&t={self.dl_sig(b['id'], exp)}",
                "file_name": naming.file_name(name, b["version"])}

    async def dl_bytes(self, build_id: int, exp: int, sig: str) -> tuple[str, bytes]:
        if exp < time.time() or not hmac.compare_digest(sig or "", self.dl_sig(build_id, exp)):
            raise ApkError("הקישור פג תוקף. פתח אותו שוב מהאפליקציה.")
        b = self.db.one("SELECT b.*, a.user_id, a.repo, a.name FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id "
                        "WHERE b.id=?", (build_id,))
        if not b or not b["asset_id"]:
            raise ApkError("הקובץ לא נמצא.")
        return naming.file_name(b["name"], b["version"]), await self.gh(b["user_id"]).asset(b["repo"], b["asset_id"])


STEP_LABEL = {"Run actions/checkout@v4": "הורדת הקוד", "Read app.json": "קריאת ההגדרות",
              "Run actions/setup-java@v4": "הכנת Java", "Signing key": "מפתח החתימה",
              "Run actions/setup-node@v4": "הכנת Node", "Run actions/setup-python@v5": "הכנת Python",
              "Capacitor project": "יצירת פרויקט האנדרואיד", "Gradle (project without wrapper)": "הכנת Gradle",
              "Run gradle/actions/setup-gradle@v4": "הכנת Gradle", "Build": "בניית האפליקציה",
              "Sign check": "חתימה ובדיקה", "Release": "פרסום הגרסה"}


class Factory(MiniAppMixin):
    def __init__(self, hub, http=None):
        self.hub = hub
        self.db = hub.db
        self._http = http                      # injected in tests; otherwise a real httpx client
        self._tick_lock = asyncio.Lock()
        self._busy: set[int] = set()           # apps being prepared right now (AI writing, committing)
        self.tasks: dict[str, dict] = {}       # Mini App: long operations (create, upgrade, fix) and their progress
        self.uploads: dict[str, dict] = {}     # Mini App: zip / picture sent before the create or upgrade request
        self._live: dict[int, tuple[float, list]] = {}   # build id -> (time, steps) from GitHub, cached for a moment

    # ================================================================== access and GitHub account
    def can_use(self, uid: int) -> bool:
        if self.hub.is_admin(uid):
            return True
        return getattr(self.hub.s, "apk_access", "admins") == "users" and self.hub.is_allowed(uid)

    def token(self, uid: int) -> str:
        raw = self.db.meta_get(TOKEN_META.format(uid), "")
        if not raw:
            return ""
        try:
            return decrypt(self.hub.s.secret_key, raw)
        except ValueError:
            return ""

    def login(self, uid: int) -> str:
        return self.db.meta_get(LOGIN_META.format(uid), "")

    def gh(self, uid: int) -> GitHub:
        t = self.token(uid)
        if not t:
            raise ApkError("עוד לא חיברת חשבון GitHub. שלח /github ואת הטוקן שלך (ההודעה נמחקת מיד).")
        return GitHub(t, self._http)

    async def connect(self, uid: int, token: str) -> dict:
        token = (token or "").strip()
        if not re.fullmatch(r"(ghp_|github_pat_|gho_|ghu_)[A-Za-z0-9_]{20,}", token):
            raise ApkError("זה לא נראה כמו טוקן של GitHub. טוקן מתחיל ב-ghp_ (קלאסי) או ב-github_pat_ (fine-grained).")
        gh = GitHub(token, self._http)
        try:
            me = await gh.me()
        except GitHubError as e:
            raise ApkError(e.he) from None
        self.db.meta_set(TOKEN_META.format(uid), encrypt(self.hub.s.secret_key, token))
        self.db.meta_set(LOGIN_META.format(uid), me.get("login", ""))
        return {"login": me.get("login", ""), "name": me.get("name") or "", "fine_grained": token.startswith("github_pat_")}

    def disconnect(self, uid: int) -> None:
        self.db.x("DELETE FROM meta WHERE k IN (?,?)", (TOKEN_META.format(uid), LOGIN_META.format(uid)), mark_dirty=False)

    def private_default(self, uid: int) -> bool:
        return self.db.meta_get(PRIVATE_META.format(uid), "1") == "1"

    def set_private_default(self, uid: int, private: bool) -> None:
        self.db.meta_set(PRIVATE_META.format(uid), "1" if private else "0")

    # ================================================================== apps
    def apps(self, uid: int) -> list:
        return self.db.q("SELECT * FROM apk_apps WHERE user_id=? ORDER BY updated DESC", (uid,))

    def app(self, uid: int, app_id: int):
        row = self.db.one("SELECT * FROM apk_apps WHERE id=? AND user_id=?", (int(app_id), uid))
        if not row:
            raise ApkError("האפליקציה לא נמצאה ברשימה שלך.")
        return row

    def find(self, uid: int, name: str):
        key = (name or "").strip().strip("\"'״").casefold()
        if not key:
            return None
        for r in self.apps(uid):
            if key in (r["name"].casefold(), r["slug"], naming.repo_name(r["slug"]), r["repo"].casefold()):
                return r
        return None

    def remove(self, uid: int, app_id: int) -> str:
        row = self.app(uid, app_id)
        self.db.x("DELETE FROM apk_apps WHERE id=?", (row["id"],))
        return row["name"]

    def builds(self, app_id: int, n: int = 10) -> list:
        return self.db.q("SELECT * FROM apk_builds WHERE app_id=? ORDER BY id DESC LIMIT ?", (app_id, n))

    def build(self, uid: int, build_id: int):
        row = self.db.one("SELECT b.*, a.user_id FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id WHERE b.id=?",
                          (int(build_id),))
        if not row or row["user_id"] != uid:
            raise ApkError("הבנייה לא נמצאה.")
        return row

    def active_build(self, app_id: int):
        return self.db.one("SELECT * FROM apk_builds WHERE app_id=? AND status IN ('queued','running') "
                           "ORDER BY id DESC LIMIT 1", (app_id,))

    def _signing(self, row) -> dict | None:
        if not row["keystore_enc"]:
            return None
        try:
            return json.loads(decrypt(self.hub.s.secret_key, row["keystore_enc"]))
        except (ValueError, json.JSONDecodeError):
            return None

    def _tpl(self, row, version: str) -> dict:
        d = dict(row)
        d["asset"] = naming.asset_name(row["slug"], version)
        ax = getattr(self.hub, "apkx", None)
        if ax is not None:                         # wave 10: the bot's own apps get the native switches that are on
            try:
                d.update(ax.native_config(row))
            except Exception:  # noqa: BLE001 - a problem here never stops a build
                pass
        return d

    # ================================================================== create
    async def free_slug(self, uid: int, gh: GitHub, owner: str, slug: str) -> str:
        base, n = slug, 1
        while True:
            cand = base if n == 1 else f"{base}-{n}"
            mine = self.db.one("SELECT 1 FROM apk_apps WHERE user_id=? AND slug=?", (uid, cand))
            if not mine and not await gh.repo(f"{owner}/{naming.repo_name(cand)}"):
                return cand
            n += 1
            if n > 30:
                raise ApkError("לא מצאתי שם פנוי לריפו. בחר שם אחר.")

    async def create(self, uid: int, name: str, mode: str, *, url: str = "", files: dict | None = None,
                     description: str = "", icon: bytes | None = None, slug: str = "", private: bool | None = None,
                     progress=None):
        name = re.sub(r"\s+", " ", (name or "").strip())[:30]
        if not name:
            raise ApkError("חסר שם לאפליקציה.")
        if mode not in MODES_HE:
            raise ApkError("סוג מקור לא מוכר.")
        say = progress or (lambda _t: asyncio.sleep(0))
        gh = self.gh(uid)
        owner = self.login(uid) or (await gh.me())["login"]
        slug = await self.free_slug(uid, gh, owner, naming.clean_slug(slug) if slug else naming.slugify(name))
        private = self.private_default(uid) if private is None else private
        app = {"name": name, "slug": slug, "mode": mode, "url": "", "package": naming.package_id(owner, slug),
               "color": template.color_for(slug), "java": "", "icon": ""}
        notes = "גרסה ראשונה"

        if mode == "url":
            app["url"] = check_url(url)
            source = template.url_pages(app)
        elif mode == "web":
            source = {"www/" + p: b for p, b in (files or {}).items()}
            if "www/index.html" not in source:
                raise ApkError("לא מצאתי index.html בקובץ.")
        elif mode == "native":
            source = dict(files or {})
            if not source:
                raise ApkError("הפרויקט ריק.")
        else:                                               # ai
            if len((description or "").strip()) < 10:
                raise ApkError("כתוב תיאור קצת יותר מפורט של האפליקציה (לפחות משפט).")
            await say("✍️ ה-AI כותב את האפליקציה. זה לוקח בדרך כלל דקה עד שלוש…")
            try:
                source, note = await A.write_app(self.hub.router, name, description, self.hub.model_pref(uid))
            except AllProvidersFailed:
                raise ApkError("אף מנוע AI לא זמין כרגע. נסה שוב בעוד כמה דקות, או בחר מודל אחר ב-/model.") from None
            if "www/index.html" not in source:
                raise ApkError("ה-AI לא החזיר אפליקציה שלמה (חסר index.html). נסה שוב, או בחר מודל חזק יותר ב-/model.")
            notes = note or notes

        extra: dict[str, bytes] = {}
        if mode != "native":
            if icon:
                try:
                    ic, fg, app["color"] = template.icons_from_photo(icon)
                except ValueError as e:
                    raise ApkError(str(e)) from None
            else:
                ic, fg = template.make_icons(name, app["color"])
            extra = {"icons/icon.png": ic, "icons/foreground.png": fg, "README.md": template.readme(app, owner)}
            app["icon"] = template.thumb(ic)

        await say(f"📦 יוצר ריפו {'פרטי' if private else 'ציבורי'} {naming.repo_name(slug)}…")
        try:
            repo = await gh.create_repo(naming.repo_name(slug), private, f"{name} · Android app (APK factory)")
        except GitHubError as e:
            raise ApkError(e.he) from None
        full, branch = repo["full_name"], repo.get("default_branch") or "main"
        ks = keystore.make(name)
        now = time.time()
        app_id = self.db.x(
            "INSERT INTO apk_apps(user_id,name,slug,repo,branch,package,mode,url,color,java,private,keystore_enc,"
            "icon,status,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, name, slug, full, branch, app["package"], mode, app["url"], app["color"], "", 1 if private else 0,
             encrypt(self.hub.s.secret_key, json.dumps(ks)), app["icon"], "building", now, now))
        row = self.db.one("SELECT * FROM apk_apps WHERE id=?", (app_id,))
        self._busy.add(app_id)
        try:
            await say("🔐 שומר את מפתח החתימה בריפו…")
            await gh.set_secrets(full, {"ANDROID_KEYSTORE": ks["b64"], "ANDROID_KEYSTORE_PASSWORD": ks["password"],
                                        "ANDROID_KEY_ALIAS": ks["alias"]})
            version, code = naming.FIRST_VERSION, 1
            files_out = {**source, **extra, **template.managed_files(self._tpl(row, version), version, code, notes)}
            await gh.commit(full, branch, files_out, f"{name} v{version}: {notes}"[:200])
            return await self._start_build(row, gh, version, code, "create", notes)
        except GitHubError as e:
            self.db.x("UPDATE apk_apps SET status='failed', last_error=?, updated=? WHERE id=?", (e.he, time.time(), app_id))
            raise ApkError(e.he) from None
        finally:
            self._busy.discard(app_id)

    # ================================================================== the bot's own movies app
    # The bot's own pages as Android apps, three separate apps (each its own icon, package and sign-in).
    # kind -> (name, slug, page, icon, older names to rename)
    BOT_APPS = {
        "movies": ("הסרטים", "movies", "movies.html?app=1", "movies.png", ("סרטים ומוזיקה",)),
        "music": ("המוזיקה", "music", "music.html?app=1", "music.png", ()),
        "admin": ("ניהול הבוט", "admin", "index.html?app=1&tab=admin", "admin.png", ()),
    }
    BOT_APP_HE = {"movies": "אפליקציית הסרטים", "music": "אפליקציית המוזיקה", "admin": "אפליקציית הניהול"}
    MOVIES_NAME = BOT_APPS["movies"][0]

    def bot_app_url(self, kind: str = "movies") -> str:
        base = (self.hub.s.public_url or "").rstrip("/")
        if not base.startswith("https://"):
            raise ApkError("כדי לבנות את האפליקציות של הבוט צריך כתובת ציבורית ב-https לבוט (PUBLIC_URL).")
        return f"{base}/{self.BOT_APPS[kind][2]}"

    def bot_app_row(self, uid: int, kind: str = "movies"):
        page = "/" + self.BOT_APPS[kind][2].split("?")[0]
        for r in self.apps(uid):
            if r["mode"] == "url" and page in (r["url"] or ""):
                return r
        return None

    async def bot_app(self, uid: int, kind: str = "movies", progress=None):
        """One tap: a page of the bot as an Android app (sign in once through the bot). Built again = a new
        version that installs over the old one."""
        if kind not in self.BOT_APPS:
            raise ApkError("אפליקציה לא מוכרת.")
        if kind == "admin" and not self.hub.is_admin(uid):
            raise ApkError("אפליקציית הניהול זמינה למנהלים בלבד.")
        name, slug, _page, icon_file, old_names = self.BOT_APPS[kind]
        url = self.bot_app_url(kind)
        row = self.bot_app_row(uid, kind)
        if row:
            if row["name"] in old_names:              # 2.5.0 called the movies app "סרטים ומוזיקה"
                self.db.x("UPDATE apk_apps SET name=? WHERE id=?", (name, row["id"]))
            return await self.upgrade(uid, row["id"], "rebuild" if row["url"] == url else "url", url=url,
                                      progress=progress)
        icon = None
        p = Path(__file__).resolve().parent.parent.parent / "web" / "icons" / icon_file
        if p.exists():
            icon = p.read_bytes()
        return await self.create(uid, name, "url", url=url, icon=icon, slug=slug, progress=progress)

    # the names the rest of the bot already uses for the movies app
    def movies_url(self) -> str:
        return self.bot_app_url("movies")

    def movies_row(self, uid: int):
        return self.bot_app_row(uid, "movies")

    async def movies_app(self, uid: int, progress=None):
        return await self.bot_app(uid, "movies", progress=progress)

    # ================================================================== upgrade
    async def _editable(self, gh: GitHub, row) -> tuple[list[dict], dict[str, dict]]:
        tree = await gh.tree(row["repo"], row["branch"])
        web = row["mode"] != "native"
        ed = {}
        for e in tree:
            p = e["path"]
            if web and not p.startswith("www/"):
                continue
            if not web and (p.startswith((".github/", ".apk/")) or p == "app.json" or p.endswith(".lock")):
                continue
            if is_text(p) and e.get("size", 0) <= 200_000:
                ed[p] = e
        return tree, ed

    async def _load(self, gh: GitHub, row, entries: list[dict]) -> dict[str, bytes]:
        out = {}
        for e in entries:
            out[e["path"]] = await gh.blob(row["repo"], e["sha"])
        return out

    async def _choose(self, gh: GitHub, row, ed: dict[str, dict], task: str, uid: int) -> dict[str, bytes]:
        total = sum(e.get("size", 0) for e in ed.values())
        if total <= 70_000:
            return await self._load(gh, row, list(ed.values()))
        picks = await A.pick_files(self.hub.router, [(p, e.get("size", 0)) for p, e in ed.items()], task,
                                   self.hub.model_pref(uid))
        if not picks:                                       # fall back to the biggest likely-main files
            picks = sorted(ed, key=lambda p: (not p.endswith(("index.html", "MainActivity.kt", "MainActivity.java")),
                                              -ed[p].get("size", 0)))[:6]
        return await self._load(gh, row, [ed[p] for p in picks])

    async def upgrade(self, uid: int, app_id: int, kind: str, *, request: str = "", files: dict | None = None,
                      zip_bytes: bytes | None = None, url: str = "", icon: bytes | None = None, progress=None):
        row = self.app(uid, app_id)
        if row["id"] in self._busy or self.active_build(row["id"]):
            raise ApkError("כבר יש בנייה פעילה לאפליקציה הזו. חכה שתסתיים (או בטל אותה) ואז נסה שוב.")
        say = progress or (lambda _t: asyncio.sleep(0))
        gh = self.gh(uid)
        version, code = naming.next_version(row["version"]), int(row["build"] or 0) + 1
        changed: dict[str, bytes] = {}
        delete: set[str] = set()
        notes = KIND_HE.get(kind, "עדכון")
        new = dict(row)
        self._busy.add(row["id"])
        try:
            if kind == "ai":
                if len((request or "").strip()) < 3:
                    raise ApkError("כתוב מה לשנות באפליקציה.")
                await say("🔎 קורא את הקוד של האפליקציה מהריפו…")
                tree, ed = await self._editable(gh, row)
                if not ed:
                    raise ApkError("לא מצאתי בריפו קבצים שאפשר לערוך.")
                current = await self._choose(gh, row, ed, request, uid)
                await say("✍️ ה-AI עורך את האפליקציה…")
                try:
                    changed, delete, note = await A.edit_app(self.hub.router, current, request, row["mode"] != "native",
                                                             self.hub.model_pref(uid),
                                                             [p for p in ed if p not in current])
                except AllProvidersFailed:
                    raise ApkError("אף מנוע AI לא זמין כרגע. נסה שוב בעוד כמה דקות.") from None
                changed = {p: b for p, b in changed.items() if current.get(p) != b}
                known = {e["path"] for e in tree}
                delete = {p for p in delete if p in known}
                if not changed and not delete:
                    raise ApkError("ה-AI לא החזיר שינויים. נסה לנסח את הבקשה אחרת, או בחר מודל חזק יותר ב-/model.")
                notes = note or request.strip()[:200]
            elif kind == "zip":
                try:
                    mode, src = detect(read_zip(zip_bytes or b"")) if zip_bytes is not None else detect(files or {})
                except SourceError as e:
                    raise ApkError(str(e)) from None
                new["mode"] = mode
                changed = {("www/" + p if mode == "web" else p): b for p, b in src.items()}
                tree = await gh.tree(row["repo"], row["branch"])
                known = {e["path"] for e in tree}
                if mode != "native" and "icons/icon.png" not in known:
                    ic, fg = template.make_icons(row["name"], row["color"])
                    changed.update({"icons/icon.png": ic, "icons/foreground.png": fg})
                    new["icon"] = template.thumb(ic)
                keep = set(template.managed_files(self._tpl(new, version), version, code, "")) | {"README.md"}
                delete = {p for p in known if p not in changed and p not in keep and not p.startswith("icons/")}
                notes = "קוד חדש מקובץ zip"
            elif kind == "url":
                new["url"] = check_url(url)
                new["mode"] = "url"
                changed = template.url_pages(new)
                notes = f"כתובת חדשה: {new['url']}"
            elif kind == "icon":
                if row["mode"] == "native":
                    raise ApkError("בפרויקט אנדרואיד מלא האייקון נמצא בקוד שלך (res/mipmap). שנה אותו שם ושלח zip.")
                try:
                    ic, fg, new["color"] = template.icons_from_photo(icon or b"")
                except ValueError as e:
                    raise ApkError(str(e)) from None
                changed = {"icons/icon.png": ic, "icons/foreground.png": fg}
                new["icon"] = template.thumb(ic)
                notes = "אייקון חדש"
            elif kind == "java":
                new["java"] = "21" if (row["java"] or "17") == "17" else "17"
                notes = f"Java {new['java']}"
            elif kind != "rebuild":
                raise ApkError("סוג שדרוג לא מוכר.")
            await say("📤 שומר את השינויים בריפו…")
            changed.update(template.managed_files(self._tpl(new, version), version, code, notes))
            await gh.commit(row["repo"], row["branch"], changed, f"v{version}: {notes}"[:200], delete=delete)
            self.db.x("UPDATE apk_apps SET mode=?, url=?, color=?, java=?, icon=?, updated=? WHERE id=?",
                      (new["mode"], new["url"], new["color"], new["java"], new["icon"], time.time(), row["id"]))
            row = self.db.one("SELECT * FROM apk_apps WHERE id=?", (row["id"],))
            return await self._start_build(row, gh, version, code, kind, notes)
        except GitHubError as e:
            raise ApkError(e.he) from None
        finally:
            self._busy.discard(row["id"])

    async def fix(self, uid: int, build_id: int, progress=None):
        """The AI reads the error log and the relevant files, commits a fix, and the same version is built again."""
        b = self.build(uid, build_id)
        row = self.app(uid, b["app_id"])
        if b["status"] != "failed":
            raise ApkError("אפשר לתקן רק בנייה שנכשלה.")
        if row["id"] in self._busy or self.active_build(row["id"]):
            raise ApkError("כבר יש בנייה פעילה לאפליקציה הזו.")
        say = progress or (lambda _t: asyncio.sleep(0))
        gh = self.gh(uid)
        self._busy.add(row["id"])
        try:
            await say("🔎 ה-AI קורא את הלוג ואת הקוד…")
            tree, ed = await self._editable(gh, row)
            task = f"The Android build failed with this log:\n{b['log_tail'][-5000:]}"
            current = await self._choose(gh, row, ed, task, uid) if ed else {}
            try:
                changed, delete, note = await A.fix_build(self.hub.router, current, b["log_tail"], row["mode"] != "native",
                                                          self.hub.model_pref(uid), [p for p in ed if p not in current])
            except AllProvidersFailed:
                raise ApkError("אף מנוע AI לא זמין כרגע. נסה שוב בעוד כמה דקות.") from None
            changed = {p: by for p, by in changed.items() if current.get(p) != by}
            known = {e["path"] for e in tree}
            delete = {p for p in delete if p in known}
            if not changed and not delete:
                raise ApkError("ה-AI לא מצא מה לתקן בקוד" + (f": {note}" if note else ".") +
                               " אם זו תקלה זמנית של GitHub, לחץ 'נסה שוב'.")
            version, code = b["version"], int(row["build"] or 0) + 1
            notes = "תיקון: " + (note or "תיקון בנייה")
            await say("📤 שומר את התיקון ובונה שוב…")
            changed.update(template.managed_files(self._tpl(row, version), version, code, notes))
            await gh.commit(row["repo"], row["branch"], changed, f"v{version}: {notes}"[:200], delete=delete)
            return await self._start_build(row, gh, version, code, "fix", notes)
        except GitHubError as e:
            raise ApkError(e.he) from None
        finally:
            self._busy.discard(row["id"])

    async def retry(self, uid: int, build_id: int):
        """Same commit, new build (for temporary GitHub problems)."""
        b = self.build(uid, build_id)
        row = self.app(uid, b["app_id"])
        if self.active_build(row["id"]):
            raise ApkError("כבר יש בנייה פעילה לאפליקציה הזו.")
        gh = self.gh(uid)
        try:
            await self._refresh_managed(gh, row, b["version"], int(b["code"]), b["note"])
            return await self._start_build(row, gh, b["version"], int(b["code"]), b["kind"], b["note"])
        except GitHubError as e:
            raise ApkError(e.he) from None

    async def _refresh_managed(self, gh: GitHub, row, version: str, code: int, notes: str) -> int:
        """A newer bot may have fixed the build files (workflow, package.json...): put them in before building again.
        The app's own code is not touched. -> number of files that changed."""
        from ..selfsync import git_blob_sha
        files = template.managed_files(self._tpl(row, version), version, code, notes)
        remote = {e["path"]: e.get("sha") for e in await gh.tree(row["repo"], row["branch"])}
        changed = {p: b for p, b in files.items() if remote.get(p) != git_blob_sha(b)}
        if changed:
            await gh.commit(row["repo"], row["branch"], changed, f"v{version}: קובצי הבנייה עודכנו מהבוט")
        return len(changed)

    async def cancel(self, uid: int, build_id: int) -> None:
        b = self.build(uid, build_id)
        row = self.app(uid, b["app_id"])
        if b["status"] not in ("queued", "running"):
            raise ApkError("הבנייה כבר הסתיימה.")
        if b["run_id"]:
            try:
                await self.gh(uid).cancel_run(row["repo"], b["run_id"])
            except GitHubError as e:
                raise ApkError(e.he) from None
        self._finish(b["id"], row["id"], "failed", "בוטלה", "")

    # ================================================================== build tracking
    async def _start_build(self, row, gh: GitHub, version: str, code: int, kind: str, notes: str):
        rid = f"b{row['id']}-{code}-{secrets.token_hex(3)}"
        now = time.time()
        bid = self.db.x("INSERT INTO apk_builds(app_id,version,code,kind,note,request_id,status,created) "
                        "VALUES(?,?,?,?,?,?,?,?)", (row["id"], version, code, kind, notes[:300], rid, "queued", now))
        self.db.x("UPDATE apk_apps SET build=MAX(build,?), pending=?, status='building', last_error='', updated=? WHERE id=?",
                  (code, version, now, row["id"]))
        try:
            await gh.dispatch(row["repo"], template.WORKFLOW_FILE, row["branch"], {"request_id": rid})
        except GitHubError as e:
            msg = e.he
            if e.status in (403, 404):
                msg += " (אם Actions כבוי בריפו: Settings ← Actions ← Allow all actions.)"
            self._finish(bid, row["id"], "failed", msg, "")
            raise
        return self.db.one("SELECT * FROM apk_builds WHERE id=?", (bid,))

    def _finish(self, build_id: int, app_id: int, status: str, error: str, log_tail: str, **extra) -> None:
        cols = {"status": status, "error": error[:1500], "log_tail": log_tail[-8000:], "finished": time.time(), **extra}
        self.db.x(f"UPDATE apk_builds SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), build_id))
        b = self.db.one("SELECT * FROM apk_builds WHERE id=?", (build_id,))
        if status == "ok":
            self.db.x("UPDATE apk_apps SET version=?, pending='', status='ok', last_error='', updated=? WHERE id=?",
                      (b["version"], time.time(), app_id))
        else:
            self.db.x("UPDATE apk_apps SET pending='', status='failed', last_error=?, updated=? WHERE id=?",
                      (error[:500], time.time(), app_id))

    async def tick(self) -> None:
        if self._tick_lock.locked():
            return
        async with self._tick_lock:
            rows = self.db.q("SELECT b.*, a.user_id, a.repo, a.name, a.slug FROM apk_builds b "
                             "JOIN apk_apps a ON a.id=b.app_id WHERE b.status IN ('queued','running')")
            for b in rows:
                try:
                    await self._poll(b)
                except GitHubError as e:
                    log.warning("poll %s: %s", b["id"], e.message)
                except Exception:  # noqa: BLE001 - one broken build must not stop the others
                    log.exception("poll crashed for build %s", b["id"])

    async def _poll(self, b) -> None:
        uid = b["user_id"]
        if not self.token(uid):
            self._finish(b["id"], b["app_id"], "failed", "חשבון ה-GitHub נותק באמצע הבנייה.", "")
            return
        gh = self.gh(uid)
        age = time.time() - b["created"]
        if not b["run_id"]:
            run = await gh.find_run(b["repo"], template.WORKFLOW_FILE, b["request_id"])
            if not run:
                if age > 600:
                    self._finish(b["id"], b["app_id"], "failed", "GitHub לא התחיל את הבנייה תוך 10 דקות. "
                                 "בדוק שה-Actions פעיל בריפו ושלא נגמרו דקות הבנייה בחשבון.", "")
                    await self._notify_failed(uid, b["id"])
                return
            self.db.x("UPDATE apk_builds SET run_id=?, run_url=?, status='running' WHERE id=?",
                      (run["id"], run.get("html_url", ""), b["id"]))
        else:
            run = await gh.run(b["repo"], b["run_id"])
        if run.get("status") != "completed":
            if age > 3600:
                await gh.cancel_run(b["repo"], run["id"])
                self._finish(b["id"], b["app_id"], "failed", "הבנייה רצה יותר משעה ובוטלה.", "")
                await self._notify_failed(uid, b["id"])
            return
        if run.get("conclusion") == "success":
            await self._success(gh, b, run)
        else:
            await self._failure(gh, b, run)

    async def _success(self, gh: GitHub, b, run) -> None:
        rel = await gh.release(b["repo"], naming.tag(b["version"]))
        asset = None
        if rel:
            want = naming.asset_name(b["slug"], b["version"])
            assets = rel.get("assets", [])
            asset = next((a for a in assets if a.get("name") == want), None) or (assets[0] if assets else None)
        if not asset:
            self._finish(b["id"], b["app_id"], "failed", "הבנייה הצליחה אבל לא מצאתי את קובץ ה-APK בגרסה ב-GitHub.", "")
            await self._notify_failed(b["user_id"], b["id"])
            return
        self._finish(b["id"], b["app_id"], "ok", "", "", apk_url=rel.get("html_url", ""), size=int(asset.get("size", 0)),
                     asset_id=int(asset.get("id", 0)))
        await self.deliver(b["user_id"], b["id"])

    async def _failure(self, gh: GitHub, b, run) -> None:
        concl = run.get("conclusion") or "failure"
        if concl == "cancelled":
            self._finish(b["id"], b["app_id"], "failed", "הבנייה בוטלה.", "")
            text = f"🛑 הבנייה של {b['name']} v{b['version']} בוטלה."
            if not await self.hub.cards.finish(f"apk:{b['id']}", text, []):
                await self.hub.tg.send_message(b["user_id"], text)
            return
        step, log_text = "", ""
        try:
            jobs = await gh.jobs(b["repo"], run["id"])
            for j in jobs:
                bad = [s for s in j.get("steps", []) if s.get("conclusion") == "failure"]
                if bad or j.get("conclusion") == "failure":
                    step = bad[0]["name"] if bad else ""
                    log_text = await gh.job_log(b["repo"], j["id"])
                    break
        except GitHubError as e:
            log.warning("log fetch failed: %s", e.message)
        ex = excerpt(log_text)
        why = hint(ex)
        if not why and ex:
            try:
                why = await A.explain_failure(self.hub.router, step, ex)
            except Exception:  # noqa: BLE001 - the explanation is a bonus
                why = ""
        step_he = STEP_HE.get(step, f"השלב '{step}' נכשל." if step else "הבנייה נכשלה.")
        self._finish(b["id"], b["app_id"], "failed", f"{step_he}\n{why}".strip(), ex)
        await self._notify_failed(b["user_id"], b["id"])

    async def _notify_failed(self, uid: int, build_id: int) -> None:
        b = self.db.one("SELECT b.*, a.name FROM apk_builds b JOIN apk_apps a ON a.id=b.app_id WHERE b.id=?", (build_id,))
        rows = [[{"text": "🛠 נסה לתקן אוטומטית", "callback_data": f"ak:fix:{build_id}"},
                 {"text": "🔁 נסה שוב", "callback_data": f"ak:retry:{build_id}"}],
                [{"text": "📄 הלוג", "callback_data": f"ak:log:{build_id}"},
                 {"text": "📱 האפליקציה", "callback_data": f"ak:app:{b['app_id']}"}]]
        if b["run_url"]:
            rows.append([{"text": "🔗 פתח ב-GitHub", "url": b["run_url"]}])
        text = f"❌ הבנייה של {b['name']} v{b['version']} נכשלה.\n\n{b['error']}"
        if await self.hub.cards.finish(f"apk:{build_id}", text, rows, repost=True):   # the live card becomes the answer
            return
        await self.hub.tg.send_message(uid, text, reply_markup={"inline_keyboard": rows})

    async def deliver(self, uid: int, build_id: int) -> None:
        b = self.db.one("SELECT b.*, a.name, a.repo, a.slug, a.id aid FROM apk_builds b "
                        "JOIN apk_apps a ON a.id=b.app_id WHERE b.id=?", (build_id,))
        took = int((b["finished"] or time.time()) - b["created"])
        caption = (f"✅ {b['name']} v{b['version']} מוכנה\n📦 {human_size(b['size'])} · ⏱ {took // 60}:{took % 60:02d}"
                   + (f"\n📝 {b['note'][:300]}" if b["note"] else ""))
        kb = {"inline_keyboard": [[{"text": "🔄 שדרוג", "callback_data": f"ak:app:{b['aid']}"},
                                   {"text": "📋 האפליקציות שלי", "callback_data": "ak:list"}]]}
        if b["apk_url"]:
            kb["inline_keyboard"].append([{"text": "🔗 הגרסה ב-GitHub", "url": b["apk_url"]}])
        if b["size"] and b["size"] <= BOT_UPLOAD_LIMIT and b["asset_id"]:
            try:
                data = await self.gh(uid).asset(b["repo"], b["asset_id"])
                await self.hub.tg.send_document_bytes(uid, naming.file_name(b["name"], b["version"]), data, caption,
                                                      reply_markup=kb)
                v = getattr(self.hub, "vault", None)
                if v is not None and v.ready() and v.topic("apk"):          # 2.31.0: a copy in 📱 of the storage group
                    try:
                        await v.put_bytes(naming.file_name(b["name"], b["version"]), data, caption.split("\n")[0], topic="apk")
                    except Exception as e:  # noqa: BLE001
                        log.info("apk to vault: %s", e)
                return
            except (GitHubError, ApkError) as e:
                caption += f"\n⚠️ לא הצלחתי לצרף את הקובץ ({getattr(e, 'he', str(e))[:120]}). הורד מהקישור."
        else:
            caption += "\n📎 הקובץ גדול מ-50MB, אז הוא זמין להורדה בקישור (בוטים לא יכולים לשלוח קבצים גדולים יותר)."
        await self.hub.tg.send_message(uid, caption, reply_markup=kb)

    async def latest(self, uid: int, app_id: int) -> None:
        row = self.app(uid, app_id)
        b = self.db.one("SELECT * FROM apk_builds WHERE app_id=? AND status='ok' ORDER BY id DESC LIMIT 1", (row["id"],))
        if not b:
            raise ApkError("עוד אין גרסה מוכנה של האפליקציה הזו.")
        await self.deliver(uid, b["id"])

    async def versions(self, uid: int, app_id: int) -> list[dict]:
        row = self.app(uid, app_id)
        try:
            rels = await self.gh(uid).releases(row["repo"])
        except GitHubError as e:
            raise ApkError(e.he) from None
        return [{"tag": r.get("tag_name", ""), "url": r.get("html_url", ""), "date": (r.get("published_at") or "")[:10],
                 "size": sum(a.get("size", 0) for a in r.get("assets", []))} for r in rels]

    def signing_backup(self, uid: int, app_id: int) -> tuple[str, bytes, str]:
        row = self.app(uid, app_id)
        ks = self._signing(row)
        if not ks:
            raise ApkError("מפתח החתימה של האפליקציה הזו לא שמור בבוט (היא יובאה מ-GitHub). הוא קיים רק כסוד בריפו.")
        cap = (f"🔑 מפתח החתימה של {row['name']}\nסיסמה: {ks['password']}\nכינוי (alias): {ks['alias']}\n\n"
               "שמור את הקובץ ואת הסיסמה במקום בטוח ומחק את ההודעה מהצ'אט. בלי המפתח הזה אי אפשר לפרסם עדכונים "
               "לאפליקציה הזו.")
        return f"{naming.repo_name(row['slug'])}-signing.p12", base64.b64decode(ks["b64"]), cap

    async def import_repos(self, uid: int) -> list[str]:
        """apk-* repos made by the factory that are not in the list (after a reinstall of the bot) come back."""
        gh = self.gh(uid)
        added = []
        try:
            repos = await gh.my_repos(naming.REPO_PREFIX)
            for r in repos:
                if self.db.one("SELECT 1 FROM apk_apps WHERE user_id=? AND repo=?", (uid, r["full_name"])):
                    continue
                branch = r.get("default_branch") or "main"
                raw = await gh.file(r["full_name"], "app.json", branch)
                try:
                    meta = json.loads(raw or b"{}")
                except ValueError:
                    continue
                if not meta.get("factory") or not meta.get("package"):
                    continue
                now = time.time()
                slug = r["name"][len(naming.REPO_PREFIX):] or "app"
                self.db.x("INSERT OR IGNORE INTO apk_apps(user_id,name,slug,repo,branch,package,mode,url,color,java,"
                          "version,build,private,status,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (uid, meta.get("name") or slug, slug, r["full_name"], branch, meta["package"],
                           meta.get("mode", "web"), meta.get("url", ""), meta.get("color") or template.color_for(slug),
                           meta.get("java", "") if meta.get("mode") == "native" else "", meta.get("version", ""),
                           int(meta.get("build", 0) or 0), 1 if r.get("private") else 0, "ok", now, now))
                added.append(meta.get("name") or slug)
        except GitHubError as e:
            raise ApkError(e.he) from None
        return added


async def apk_loop(hub) -> None:
    """Checks running builds every 20 seconds (survives restarts: the state is in the database)."""
    await asyncio.sleep(20)
    while True:
        try:
            if hub.db.one("SELECT 1 FROM apk_builds WHERE status IN ('queued','running') LIMIT 1"):
                await hub.apk.tick()
        except Exception as e:  # noqa: BLE001
            log.warning("apk loop: %s", e)
        await asyncio.sleep(20)
