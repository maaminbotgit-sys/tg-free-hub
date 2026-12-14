"""A copy of the bot's own code in a GitHub repo (of a separate account), saved after every update.

After a new version starts (installed on the server or sent to the bot as a zip) and passes its trial, the bot
commits its code to <account>/tg-free-hub (private by default), tags it v<version> and opens a GitHub release with the
changes from CHANGELOG_HE.md. Admins only, with its own token (not the APK factory's).

Only the bot's code is read: the folder of the image (/srv/_source) or the zip of an update installed from the chat
(data/releases/<version>/source.zip). Never .env, never data/, never sessions or databases. Before anything is sent,
every file is checked for the bot's real secrets (bot token, keys, tokens); if one is found nothing is pushed.
The workflow files (.github/workflows) are not pushed, so GitHub does not run anything on this repo.
"""
import asyncio
import hashlib
import io
import logging
import os
import re
import time
import zipfile
from pathlib import Path

from . import boot
from .apk.github import GitHub, GitHubError
from .security import decrypt, encrypt
from .version import APP_VERSION

log = logging.getLogger("selfsync")

TOKEN_URL = "https://github.com/settings/tokens/new?scopes=repo&description=tg-free-hub-code"
DEFAULT_REPO = "tg-free-hub"
EXCLUDE_DIRS = {"data", ".git", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".venv", "venv", "work",
                ".idea", ".vscode", "_source"}
EXCLUDE_PREFIX = (".github/workflows/", "mobile/www/", "mobile/android/")
EXCLUDE_EXT = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".session", ".session-journal", ".pyc", ".log",
               ".zip", ".apk", ".aab", ".p12", ".jks", ".keystore", ".pem", ".key")
MAX_FILE = 20 * 2**20
MAX_TOTAL = 60 * 2**20
RETRY_AFTER = 1800
MAX_TRIES = 6


class SyncError(Exception):
    pass


def excluded(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    if any(p in EXCLUDE_DIRS for p in parts[:-1]) or path.startswith(EXCLUDE_PREFIX):
        return True
    if name == ".env" or (name.startswith(".env") and name != ".env.example") or name.endswith(".env"):
        return True
    if name in ("config.local.js", ".git-credentials", "credentials.json"):
        return True
    return name.lower().endswith(EXCLUDE_EXT)


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def changelog_section(text: str, version: str) -> str:
    m = re.search(rf"^##\s*{re.escape(version)}\s*$(.*?)(?=^##\s|\Z)", text or "", re.M | re.S)
    return m.group(1).strip() if m else ""


class SelfSync:
    def __init__(self, hub, http=None):
        self.hub = hub
        self.db = hub.db
        self._http = http
        self.root: Path | None = None            # tests: where the code is read from
        self.busy = False

    # ------------------------------------------------------------------ settings
    def _m(self, k: str, default: str = "") -> str:
        return self.db.meta_get("selfsync_" + k, default)

    def _set(self, k: str, v) -> None:
        self.db.meta_set("selfsync_" + k, str(v))

    def token(self) -> str:
        raw = self._m("token")
        if not raw:
            return ""
        try:
            return decrypt(self.hub.s.secret_key, raw)
        except ValueError:
            return ""

    def repo_full(self) -> str:
        login = self._m("login")
        return f"{login}/{self._m('repo', DEFAULT_REPO)}" if login else ""

    def private(self) -> bool:
        return self._m("private", "1") == "1"

    def status(self) -> dict:
        return {"connected": bool(self.token()), "login": self._m("login"), "repo": self.repo_full(),
                "private": self.private(), "last": self._m("last"), "at": float(self._m("at", "0") or 0),
                "sha": self._m("sha"), "error": self._m("error"), "version": APP_VERSION}

    async def connect(self, token: str) -> str:
        token = (token or "").strip()
        if not re.fullmatch(r"(ghp_|github_pat_)[A-Za-z0-9_]{20,}", token):
            raise SyncError("זה לא נראה כמו טוקן של GitHub. טוקן מתחיל ב-ghp_ או ב-github_pat_.")
        try:
            me = await GitHub(token, self._http).me()
        except GitHubError as e:
            raise SyncError(e.he) from None
        self._set("token", encrypt(self.hub.s.secret_key, token))
        self._set("login", me.get("login", ""))
        self._set("last", "")                     # a new account: save the code there too
        return me.get("login", "")

    def disconnect(self) -> None:
        for k in ("token", "login", "last", "sha", "error", "tries"):
            self.db.x("DELETE FROM meta WHERE k=?", ("selfsync_" + k,), mark_dirty=False)

    def set_repo(self, name: str) -> str:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.")[:80]
        if not name:
            raise SyncError("שם ריפו לא תקין. אותיות באנגלית, מספרים, מקף ונקודה.")
        self._set("repo", name)
        self._set("last", "")
        return name

    async def set_private(self, private: bool) -> None:
        self._set("private", "1" if private else "0")
        full = self.repo_full()
        if self.token() and full:
            gh = GitHub(self.token(), self._http)
            try:
                if await gh.repo(full):
                    await gh.set_private(full, private)
            except GitHubError as e:
                raise SyncError(e.he) from None

    # ------------------------------------------------------------------ the code
    def _release_zip(self) -> Path | None:
        st = boot.load_state()
        z = boot.releases_dir() / APP_VERSION / "source.zip"
        if os.environ.get("HUB_CODE_VERSION") == APP_VERSION and st.get("active") == APP_VERSION and z.exists():
            return z
        return None

    def source_files(self) -> tuple[dict[str, bytes], str]:
        """({path: bytes}, where). Only the bot's own code, filtered."""
        from .apk.source import safe_path, strip_root
        files: dict[str, bytes] = {}
        z = None if self.root else self._release_zip()
        if z:
            where = "עדכון שהותקן מהבוט"
            with zipfile.ZipFile(io.BytesIO(z.read_bytes())) as zf:
                raw = {}
                for info in zf.infolist():
                    p = safe_path(info.filename)
                    if not info.is_dir() and p and info.file_size <= MAX_FILE:
                        raw[p] = zf.read(info)
            files = strip_root(raw)
        else:
            base = self.root or (boot.ROOT / "_source" if (boot.ROOT / "_source").is_dir() else boot.ROOT)
            where = "השרת"
            for dirpath, dirnames, names in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
                for n in names:
                    full = Path(dirpath) / n
                    rel = full.relative_to(base).as_posix()
                    if full.is_symlink() or not full.is_file() or full.stat().st_size > MAX_FILE:
                        continue
                    files[rel] = full.read_bytes()
        files = {p: b for p, b in files.items() if not excluded(p)}
        if sum(len(b) for b in files.values()) > MAX_TOTAL:
            raise SyncError("הקוד גדול מ-60MB. לא העליתי.")
        if "app/version.py" not in files:
            raise SyncError("לא מצאתי את הקוד של הבוט (חסר app/version.py).")
        return files, where

    def secrets(self) -> list[str]:
        """The bot's real secrets right now: none of them may appear in a pushed file."""
        s = self.hub.s
        vals = [s.bot_token, s.secret_key, getattr(s, "tmdb_api_key", ""), str(getattr(s, "tg_api_hash", "") or "")]
        for r in self.db.q("SELECT k, v FROM meta WHERE k LIKE 'gh_token:%' OR k IN ('selfsync_token', 'tmdb_key_enc', "
                           "'tg_user_session_enc', 'tg_api_enc')"):
            try:
                v = decrypt(s.secret_key, r["v"])
            except ValueError:
                continue
            vals += [v] + [x for x in re.split(r"[\s:|,;\"{}]+", v) if len(x) >= 12]     # also the parts of a pair
        try:
            for r in self.db.q("SELECT key_enc FROM api_keys"):
                try:
                    vals.append(decrypt(s.secret_key, r["key_enc"]))
                except ValueError:
                    pass
        except Exception:  # noqa: BLE001 - older databases
            pass
        return [v for v in vals if v and len(v) >= 8]

    def leaks(self, files: dict[str, bytes]) -> list[str]:
        sec = [v.encode() for v in self.secrets()]
        return [p for p, b in files.items() if any(v in b for v in sec)]

    # ------------------------------------------------------------------ push
    async def push(self, force: bool = False) -> dict:
        token = self.token()
        if not token:
            raise SyncError("עוד לא חיברת חשבון GitHub לקוד של הבוט. שלח /coderepo ואת הטוקן.")
        if self.busy:
            raise SyncError("כבר שומר את הקוד. חכה רגע.")
        self.busy = True
        try:
            files, where = await asyncio.to_thread(self.source_files)
            bad = self.leaks(files)
            if bad:
                raise SyncError("מצאתי סוד של הבוט (טוקן או מפתח) בתוך קובץ בקוד, אז לא העליתי כלום: "
                                + ", ".join(bad[:5]) + ". מחק אותו מהקובץ ונסה שוב.")
            gh = GitHub(token, self._http)
            full = self.repo_full()
            repo = await gh.repo(full)
            if not repo:
                repo = await gh.create_repo(full.split("/", 1)[1], self.private(),
                                            "הקוד של הבוט tg-free-hub · נשמר אוטומטית אחרי כל עדכון")
            branch = repo.get("default_branch") or "main"
            remote = {e["path"]: e["sha"] for e in await gh.tree(full, branch)}
            changed = {p: b for p, b in files.items() if remote.get(p) != git_blob_sha(b)}
            delete = {p for p in remote if p not in files and not p.startswith(".github/")}
            tag = f"v{APP_VERSION}"
            if changed or delete:
                sha = await gh.commit(full, branch, changed, f"{tag} · {where}", delete=delete)
            else:
                sha = (await gh.head(full, branch))
            await gh.set_tag(full, tag, sha)
            if not await gh.release(full, tag):
                notes = changelog_section(files.get("CHANGELOG_HE.md", b"").decode("utf-8", "replace"), APP_VERSION)
                await gh.create_release(full, tag, f"גרסה {APP_VERSION}",
                                        (notes or f"גרסה {APP_VERSION}") + f"\n\nנשמר אוטומטית ({where}).")
            self._set("last", APP_VERSION)
            self._set("sha", sha)
            self._set("at", time.time())
            self._set("error", "")
            self._set("tries", 0)
            return {"repo": full, "sha": sha[:7], "changed": len(changed), "deleted": len(delete), "files": len(files),
                    "where": where, "url": f"https://github.com/{full}/tree/{tag}"}
        except GitHubError as e:
            self._set("error", e.he)
            raise SyncError(e.he) from None
        except SyncError as e:
            self._set("error", str(e))
            raise
        finally:
            self.busy = False

    # ------------------------------------------------------------------ after an update
    def due(self) -> bool:
        if not self.token() or self._m("last") == APP_VERSION:
            return False
        if os.environ.get("HUB_BOOT") == "1" and boot.load_state().get("trial") == APP_VERSION:
            return False                          # still on trial: only a version that came up is saved
        return int(self._m("tries", "0") or 0) < MAX_TRIES

    async def run_once(self) -> dict | None:
        if not self.due():
            return None
        try:
            r = await self.push()
        except SyncError as e:
            tries = int(self._m("tries", "0") or 0) + 1
            self._set("tries", tries)
            if tries == 1:
                await self.hub.notify_admins(f"⚠️ לא הצלחתי לשמור ב-GitHub את הקוד של גרסה {APP_VERSION}: {e}\n"
                                             "אנסה שוב בעוד חצי שעה. אפשר גם /coderepo ← שמור עכשיו.")
            return {"error": str(e)}
        if r["changed"] or r["deleted"]:
            await self.hub.notify_admins(f"💾 הקוד של גרסה {APP_VERSION} נשמר ב-GitHub: {r['repo']} "
                                         f"({r['changed']} קבצים השתנו). {r['url']}")
        return r

    async def loop(self, first_wait: float = 90) -> None:
        await asyncio.sleep(first_wait)
        while True:
            try:
                r = await self.run_once()
            except Exception as e:  # noqa: BLE001
                log.warning("code backup: %s", e)
                r = None
            await asyncio.sleep(RETRY_AFTER if r and r.get("error") else 120)
