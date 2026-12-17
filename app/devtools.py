"""Wave 8, part D (2.23.0): development, tests and documentation tools. Every runtime idea is behind its own switch.

Updates:   dry_run_updates, auto_tests_on_update            (updater / update_ui)
Config:    config_schema, config_diff, structured_logging, schema_migrate
Insight:   metrics_endpoint, debug_mode, api_docs_page, run_tests_panel, version_everywhere
Docs:      docs_in_bot, docs_link_check, auto_changelog, plugin_examples
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import secrets
import sys
import time
import traceback

from . import features

on = features.on
log = logging.getLogger("hub.dev")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = ("START_HERE_HE.md", "README_HE.md", "FEATURES_HE.md", "MOVIES_HE.md", "MUSIC_HE.md", "TGUSER_HE.md", "APK_HE.md", "REMOTE_HE.md",
        "SELFDEV_HE.md", "PHONE_HE.md", "TERMUX_HE.md", "GITHUB_HE.md", "CHANGELOG_HE.md", "BUGS_HE.md")


# ====================================================================== config_schema
def validate_settings(s) -> list[dict]:
    """Every setting with a value that cannot work, and why (instead of a crash later)."""
    out = []

    def bad(name, why, level="bad"):
        out.append({"level": level, "name": name, "detail": why})
    if s.bot_token and not re.fullmatch(r"\d{6,}:[\w-]{30,}", s.bot_token):
        bad("BOT_TOKEN", "לא בפורמט של טוקן מ-BotFather (מספר:מחרוזת)")
    if s.public_url and not re.match(r"^https://[^\s/]+", s.public_url):
        bad("PUBLIC_URL", "צריך להתחיל ב-https:// (טלגרם לא שולח webhook לכתובת http)")
    if s.public_url.endswith("/"):
        bad("PUBLIC_URL", "בלי / בסוף", "warn")
    if s.send_mode not in ("copy", "forward"):
        bad("SEND_MODE", "רק copy או forward")
    if not 1 <= s.context_messages <= 100:
        bad("CONTEXT_MESSAGES", "בין 1 ל-100")
    if not 5 <= s.ai_timeout <= 600:
        bad("AI_TIMEOUT", "בין 5 ל-600 שניות")
    if s.ai_rate_per_min < 0:
        bad("AI_RATE_PER_MIN", "לא שלילי (0 = בלי הגבלה)")
    if s.max_download_mb <= 0 or s.max_download_mb > 4000:
        bad("MAX_DOWNLOAD_MB", "בין 1 ל-4000")
    if s.phone_mode not in ("critical", "all"):
        bad("PHONE_MODE", "רק critical או all")
    if s.apk_access not in ("admins", "users"):
        bad("APK_ACCESS", "רק admins או users")
    if s.music_youtube not in ("all", "admins", "off"):
        bad("MUSIC_YOUTUBE", "רק all, admins או off")
    if s.dl_max_quality not in ("360", "480", "720", "1080", "best"):
        bad("DL_MAX_QUALITY", "360 / 480 / 720 / 1080 / best")
    if s.tg_api_id and not s.tg_api_hash:
        bad("TG_API_HASH", "יש TG_API_ID בלי TG_API_HASH")
    if any(not re.match(r"^(\*|https?://[^\s/]+|capacitor://\S+)$", o) for o in s.cors_origins):
        bad("CORS_ORIGINS", "כל כתובת צריכה להיות https://... (בלי נתיב) או *", "warn")
    d = os.path.dirname(os.path.abspath(s.db_path)) if s.db_path not in (":memory:", "") else ""
    if d and not os.access(d if os.path.isdir(d) else os.path.dirname(d), os.W_OK):
        bad("DB_PATH", f"אין הרשאת כתיבה לתיקייה {d}")
    return out


def config_diff(s, reg=None) -> dict:
    """config_diff: what differs from the defaults: settings (secrets masked) and switches."""
    from .config import Settings
    base = Settings()
    sets = []
    for f in dataclasses.fields(Settings):
        cur, dflt = getattr(s, f.name), getattr(base, f.name)
        if cur != dflt:
            secret = re.search(r"token|secret|hash|session|key|seed", f.name)
            show = "***" if secret and cur else (sorted(cur) if isinstance(cur, set) else cur)
            sets.append({"name": f.name.upper(), "value": show, "default": "***" if secret and dflt else (sorted(dflt) if isinstance(dflt, set) else dflt)})
    sw = []
    if reg is not None:
        try:
            for row in reg.all():
                default = "on" if row["key"] in features.DEFAULT_ON or row["key"] in getattr(features, "EXISTING_ON", set()) else "off"
                if row.get("state") and row["state"] != default:
                    sw.append({"key": row["key"], "name": row.get("name", ""), "state": row["state"], "default": default})
        except Exception:  # noqa: BLE001
            pass
    return {"settings": sets, "switches": sw}


# ====================================================================== structured_logging
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d = {"ts": round(record.created, 3), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        if record.exc_info:
            d["exc"] = self.formatException(record.exc_info)[-2000:]
        return json.dumps(d, ensure_ascii=False)


def apply_logging() -> bool:
    if not on("structured_logging"):
        return False
    root = logging.getLogger()
    for h in root.handlers:
        if type(h).__name__ != "RingLog":
            h.setFormatter(JsonFormatter())
    return True


# ====================================================================== schema_migrate
MIGRATIONS: list[tuple[int, str, str]] = [
    (1, "users.inactive / source / consent (wave 7-8)", ""),
    (2, "movie_sources.dead (wave 8)", "ALTER TABLE movie_sources ADD COLUMN dead INTEGER NOT NULL DEFAULT 0"),
    (3, "index: sent_log by time", "CREATE INDEX IF NOT EXISTS idx_sent_ts ON sent_log(ts)"),
    (4, "index: chat_log by user and time", "CREATE INDEX IF NOT EXISTS idx_chatlog_user_ts ON chat_log(user_id, ts)"),
]


def migrate(db) -> list[str]:
    """schema_migrate: numbered, recorded upgrades of the database (each runs once; a column that already exists is fine)."""
    with db._lock:
        c = db.conn
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied REAL NOT NULL)")
        have = {r[0] for r in c.execute("SELECT version FROM schema_migrations")}
        done = []
        for v, name, sql in MIGRATIONS:
            if v in have:
                continue
            if sql:
                try:
                    c.execute(sql)
                except Exception as e:  # noqa: BLE001 - "duplicate column" / missing table on a fresh database
                    if "duplicate column" not in str(e) and "no such table" not in str(e):
                        log.warning("migration %s: %s", v, e)
                        continue
            c.execute("INSERT INTO schema_migrations(version,name,applied) VALUES(?,?,?)", (v, name, time.time()))
            done.append(f"{v}: {name}")
        c.commit()
    return done


class Dev:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.tests: dict = {}
        self.task: asyncio.Task | None = None

    # ================================================================ metrics_endpoint
    def metrics_token(self) -> str:
        t = self.db.meta_get("dev:metrics_token", "")
        if not t:
            t = secrets.token_urlsafe(18)
            self.db.meta_set("dev:metrics_token", t)
        return t

    def metrics(self) -> str:
        """Prometheus text format: users, titles, songs, jobs, requests, latency, AI calls today."""
        db = self.db
        lines = []

        def g(name, val, help_="", typ="gauge"):
            if help_:
                lines.append(f"# HELP hub_{name} {help_}")
            lines.append(f"# TYPE hub_{name} {typ}")
            lines.append(f"hub_{name} {val}")
        g("users_total", db.one("SELECT COUNT(*) c FROM users")["c"], "users ever seen")
        g("users_active_24h", db.one("SELECT COUNT(*) c FROM users WHERE last_seen>?", (time.time() - 86400,))["c"])
        g("titles_total", db.one("SELECT COUNT(*) c FROM movies WHERE hidden=0 AND rvis(id)")["c"])
        g("songs_ready_total", db.one("SELECT COUNT(*) c FROM music_tracks WHERE status='ready'")["c"])
        J = getattr(self.hub, "jobs", None)
        g("jobs_running", len([j for j in J.items.values() if j.active]) if J else 0)
        perf = getattr(self.hub, "perf", None)
        if perf:
            g("http_requests_total", perf.req_count, "HTTP requests since start", "counter")
            lat = perf.latency()
            if lat.get("avg") is not None:
                g("http_latency_avg_ms", lat["avg"])
            g("uptime_seconds", int(time.time() - perf.started))
        r = db.one("SELECT SUM(calls) c, SUM(cost) s FROM usage_daily WHERE day=?", (time.strftime("%Y-%m-%d"),))
        g("ai_calls_today", r["c"] or 0)
        g("ai_cost_today_usd", round(r["s"] or 0, 4))
        g("db_dirty", 1 if db.dirty else 0)
        from .version import APP_VERSION
        lines.append(f'hub_info{{version="{APP_VERSION}"}} 1')
        return "\n".join(lines) + "\n"

    # ================================================================ debug_mode
    def debug_token(self, new: bool = False) -> str:
        t = self.db.meta_get("dev:debug_token", "")
        if new or not t:
            t = secrets.token_urlsafe(12)
            self.db.meta_set("dev:debug_token", t)
        return t

    def debug_ok(self, header: str | None) -> bool:
        if not on("debug_mode") or not header:
            return False
        import hmac
        return hmac.compare_digest(header, self.db.meta_get("dev:debug_token", "") or "x" * 16)

    @staticmethod
    def error_details(e: BaseException) -> str:
        return "".join(traceback.format_exception(type(e), e, e.__traceback__))[-3000:]

    def info(self) -> dict:
        from .version import APP_VERSION
        import platform
        mods = {}
        for m in ("fastapi", "starlette", "httpx", "pydantic", "telethon", "PIL", "cryptography", "yt_dlp"):
            try:
                mod = __import__(m)
                mods[m] = getattr(mod, "__version__", "?")
            except Exception:  # noqa: BLE001
                mods[m] = None
        return {"version": APP_VERSION, "python": sys.version.split()[0], "platform": platform.platform(), "modules": mods,
                "db_size_mb": round(os.path.getsize(self.db.path) / 2**20, 1) if self.db.path != ":memory:" and os.path.exists(self.db.path) else 0,
                "features_on": len([k for k in features.LIVE if on(k)]), "features_total": len(features.LIVE)}

    # ================================================================ api_docs_page
    @staticmethod
    def routes(app) -> list[dict]:
        out = []
        for r in getattr(app, "routes", []):
            if isinstance(r, tuple):                       # the test stub: (method, regex, fn)
                method, rx, fn = r
                path = getattr(rx, "pattern", str(rx)).strip("^$").replace("(?P<", "{").replace(">[^/]+)", "}")
                methods = [method]
            else:
                path, fn, methods = getattr(r, "path", ""), getattr(r, "endpoint", None), sorted(getattr(r, "methods", None) or [])
            if not path.startswith("/api") and path != "/metrics":
                continue
            doc = ((getattr(fn, "__doc__", "") or "").strip().splitlines() or [""])[0][:160]
            out.append({"path": path, "methods": methods, "doc": doc, "admin": "/api/admin" in path, "public": "/api/public" in path})
        out.sort(key=lambda x: (x["path"], x["methods"]))
        return out

    # ================================================================ run_tests_panel
    async def run_tests(self) -> dict:
        if self.task and not self.task.done():
            return {"running": True}

        async def go():
            self.tests = {"running": True, "started": time.time()}
            try:
                p = await asyncio.create_subprocess_exec(sys.executable, "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider", "tests",
                                                         cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                         env=dict(os.environ, HUB_DISABLE_TTS="1"))
                out, _ = await asyncio.wait_for(p.communicate(), 900)
                txt = out.decode("utf-8", "replace")
                if "No module named pytest" in txt:                 # no pytest on the server: the standard library runner
                    p = await asyncio.create_subprocess_exec(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py",
                                                             cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                             env=dict(os.environ, HUB_DISABLE_TTS="1"))
                    out, _ = await asyncio.wait_for(p.communicate(), 900)
                    txt = out.decode("utf-8", "replace")
                self.tests = {"running": False, "ok": p.returncode == 0, "summary": summary(txt), "tail": txt[-2500:],
                              "started": self.tests["started"], "ended": time.time()}
            except Exception as e:  # noqa: BLE001
                self.tests = {"running": False, "ok": False, "summary": f"{type(e).__name__}: {e}", "tail": "", "ended": time.time()}
        self.task = asyncio.get_running_loop().create_task(go())
        return {"running": True}

    # ================================================================ docs
    def docs(self) -> list[dict]:
        out = []
        for n in DOCS:
            p = os.path.join(ROOT, n)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    head = next((ln.strip("# ").strip() for ln in f if ln.startswith("#")), n)
                out.append({"name": n, "title": head[:60], "kb": round(os.path.getsize(p) / 1024)})
        return out

    @staticmethod
    def link_check() -> list[dict]:
        """docs_link_check: links inside the guides that point to a file that is not there (and the outside links, listed)."""
        out = []
        for n in sorted(x for x in os.listdir(ROOT) if x.endswith(".md")):
            with open(os.path.join(ROOT, n), encoding="utf-8") as f:
                txt = f.read()
            for m in re.finditer(r"\[([^\]]+)\]\(([^)\s]+)\)", txt):
                target = m.group(2)
                if target.startswith(("http://", "https://")):
                    out.append({"file": n, "link": target, "kind": "web", "ok": None})
                elif target.startswith(("#", "mailto:")):
                    continue
                else:
                    path = os.path.normpath(os.path.join(ROOT, target.split("#")[0]))
                    out.append({"file": n, "link": target, "kind": "file", "ok": os.path.exists(path)})
        return out

    async def check_web_links(self, items: list[dict], limit: int = 40) -> list[dict]:
        client = self.hub.router.client
        sem = asyncio.Semaphore(4)

        async def one(x):
            async with sem:
                try:
                    r = await client.head(x["link"], timeout=10, follow_redirects=True)
                    x["ok"] = r.status_code < 400
                    x["code"] = r.status_code
                except Exception as e:  # noqa: BLE001
                    x["ok"], x["code"] = False, type(e).__name__
        web = [x for x in items if x["kind"] == "web"][:limit]
        await asyncio.gather(*(one(x) for x in web))
        return items

    def changelog(self, n: int = 10) -> str:
        """auto_changelog: the last versions (CHANGELOG_HE.md) and the admin's notes, as one markdown file."""
        try:
            txt = open(os.path.join(ROOT, "CHANGELOG_HE.md"), encoding="utf-8").read()
        except OSError:
            txt = ""
        parts = re.findall(r"^## (\S+)\s*$(.*?)(?=^## |\Z)", txt, re.M | re.S)[:n]
        out = ["# רשימת שינויים", ""]
        for v, body in parts:
            out.append(f"## {v}")
            for ln in body.strip().splitlines():
                if ln.startswith("### "):
                    out.append(ln)
                elif ln.startswith("- "):
                    out.append(re.sub(r":\*\*.*$", "**", ln) if len(ln) > 160 else ln)
            out.append("")
        try:
            notes = self.db.q("SELECT version, text, ts FROM release_notes ORDER BY id DESC LIMIT 20")
        except Exception:  # noqa: BLE001
            notes = []
        if notes:
            out += ["## הודעות שהמנהל פרסם", ""]
            for r in notes:
                out.append(f"### {r['version']} · {time.strftime('%d/%m/%Y', time.localtime(r['ts']))}")
                out.append(r["text"])
                out.append("")
        return "\n".join(out)

    @staticmethod
    def examples() -> list[dict]:
        d = os.path.join(ROOT, "app", "plugins", "examples")
        out = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d)):
                if n.endswith(".py") and not n.startswith("_"):
                    with open(os.path.join(d, n), encoding="utf-8") as f:
                        code = f.read()
                    doc = (re.search(r'"""(.*?)"""', code, re.S) or [None, ""])[1].strip().splitlines()
                    out.append({"name": n[:-3], "doc": doc[0] if doc else "", "code": code})
        return out


def summary(out: str) -> str:
    for ln in reversed(out.strip().splitlines()):
        if re.search(r"\d+ (passed|failed)|^OK|^FAILED|Ran \d+ tests", ln):
            return ln.strip("= ").strip()[:200]
    return (out.strip().splitlines() or [""])[-1][:200]
