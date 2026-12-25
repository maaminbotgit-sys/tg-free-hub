"""Wave 8, part B (2.21.0): performance and infrastructure. Every idea is behind its own switch; off = exactly the old behavior.

Database:      sqlite_wal, index_review, slow_query_log, fts_incremental
Web:           api_response_cache, gzip_responses, latency_metrics, thumb_cache_disk, responsive_images, webp_images, home_progressive
Telegram:      telegram_flood_guard, tg_send_queue, webhook_dedupe
Jobs:          job_retry, memory_guard, disk_guard, concurrency_limit, worker_split, lite_mode_server, startup_stagger,
               graceful_shutdown, startup_selfcheck
Files:         auto_source_fallback, dead_file_check, sampled_file_check, smart_prefetch
Housekeeping:  tmp_cleanup_often, cache_prune, backup_compress, request_timeouts, deps_check
"""
from __future__ import annotations

import asyncio
import collections
import gzip
import hashlib
import io
import json
import logging
import os
import shutil
import sys
import time

from . import features

on = features.on
log = logging.getLogger("hub.perf")

INDEXES = [
    ("idx_sent_ts", "sent_log(ts)"), ("idx_chatlog_user_ts", "chat_log(user_id, ts)"), ("idx_chatlog_ts", "chat_log(ts)"),
    ("idx_search_log_ts", "search_log(ts)"), ("idx_search_log_q", "search_log(q)"), ("idx_music_plays_user", "music_plays(user_id, ts)"),
    ("idx_movies_type", "movies(type, hidden)"), ("idx_movies_tmdb", "movies(tmdb_id)"), ("idx_ms_season", "movie_sources(movie_id, season, episode)"),
    ("idx_users_last", "users(last_seen)"), ("idx_users_first", "users(first_seen)"), ("idx_music_status", "music_tracks(status)"),
]
NET_ERRORS = ("network error", "timed out", "timeout", "connection", "502", "503", "504", "bad gateway", "temporarily")
SIZES = (154, 342, 500, 780)


class ResponseCache:
    """api_response_cache: a tiny TTL cache for GET answers, per user and URL."""

    def __init__(self, ttl: float = 10, cap: int = 400):
        self.ttl, self.cap = ttl, cap
        self.data: "collections.OrderedDict[str, tuple[float, int, bytes, str]]" = collections.OrderedDict()
        self.hits = self.misses = 0

    @staticmethod
    def key(path: str, query: str, auth: str) -> str:
        return hashlib.sha1(f"{path}?{query}|{auth}".encode()).hexdigest()

    def get(self, k: str):
        v = self.data.get(k)
        if not v or time.time() - v[0] > self.ttl:
            self.misses += 1
            if v:
                self.data.pop(k, None)
            return None
        self.hits += 1
        self.data.move_to_end(k)
        return v[1:]

    def put(self, k: str, status: int, body: bytes, ctype: str) -> None:
        if status != 200 or len(body) > 2 * 2**20:
            return
        self.data[k] = (time.time(), status, body, ctype)
        while len(self.data) > self.cap:
            self.data.popitem(last=False)

    def clear(self) -> None:
        self.data.clear()


CACHED_PATHS = ("/api/movies/browse", "/api/movies/genres", "/api/movies/home", "/api/music/home", "/api/public/status", "/api/search/suggest")


class Perf:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.cache = ResponseCache()
        self.lat: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=200))
        self.req_count = 0
        self.slow: collections.deque = collections.deque(maxlen=100)
        self.seen_updates: collections.deque = collections.deque(maxlen=500)
        self._seen_set: set[int] = set()
        self.lite = False
        self._load_hist: collections.deque = collections.deque(maxlen=10)
        self._sem: dict[str, asyncio.Semaphore] = {}
        self._send_times: collections.deque = collections.deque(maxlen=60)
        self.started = time.time()

    # ================================================================ database
    def tune_db(self) -> list[str]:
        """sqlite_wal: WAL + synchronous NORMAL + a busy timeout. index_review: the indexes the panel's filters need."""
        done = []
        self.db.read_split = on("bug_thread_lock") and self.db.path != ":memory:"     # reads beside the writer (wave 8 D)
        with self.db._lock:
            c = self.db.conn
            if on("sqlite_wal") and self.db.path != ":memory:":
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.execute("PRAGMA busy_timeout=5000")
                c.execute("PRAGMA temp_store=MEMORY")
                done.append("wal")
            if on("index_review"):
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for name, spec in INDEXES:
                    t = spec.split("(")[0]
                    cols = [x.strip() for x in spec.split("(")[1].rstrip(")").split(",")]
                    if t not in tables:
                        continue
                    have = {r[1] for r in c.execute(f'PRAGMA table_info("{t}")')}
                    if all(col in have for col in cols):
                        c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {spec}")
                        done.append(name)
                c.execute("ANALYZE")
            if on("fts_incremental"):
                # the search index is rewritten only when a name really changed (older databases had a trigger on every update,
                # so each send counter or rating change rewrote the index row)
                r = c.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='movies_au'").fetchone()
                if r and "WHEN" not in (r[0] or ""):
                    c.execute("DROP TRIGGER movies_au")
                    c.execute("CREATE TRIGGER movies_au AFTER UPDATE OF title, title_en, orig_title ON movies "
                              "WHEN old.title IS NOT new.title OR old.title_en IS NOT new.title_en OR old.orig_title IS NOT new.orig_title BEGIN "
                              "INSERT INTO movies_fts(movies_fts, rowid, title, title_en, orig_title) VALUES('delete', old.id, old.title, old.title_en, old.orig_title); "
                              "INSERT INTO movies_fts(rowid, title, title_en, orig_title) VALUES (new.id, new.title, new.title_en, new.orig_title); END")
                    done.append("fts")
            c.commit()
        return done

    def query_hook(self, sql: str, seconds: float) -> None:
        """slow_query_log: a query over half a second is written to the log and kept for the panel."""
        if seconds >= 0.5 and on("slow_query_log"):
            short = " ".join(sql.split())[:300]
            self.slow.append({"ts": time.time(), "ms": int(seconds * 1000), "sql": short})
            log.warning("slow query %d ms: %s", int(seconds * 1000), short)

    # ================================================================ web
    def record_latency(self, path: str, ms: float) -> None:
        self.req_count += 1
        if on("latency_metrics"):
            parts = path.split("/")
            group = "/".join(p if not p.isdigit() else "{id}" for p in parts[:5])
            self.lat[group].append(ms)

    def latency(self) -> dict:
        out = []
        for g, q in self.lat.items():
            if q:
                s = sorted(q)
                out.append({"path": g, "n": len(q), "avg": round(sum(q) / len(q), 1), "p95": round(s[int(len(s) * 0.95) - 1 if len(s) > 1 else 0], 1)})
        out.sort(key=lambda x: -x["avg"])
        allv = [v for q in self.lat.values() for v in q]
        return {"avg": round(sum(allv) / len(allv), 1) if allv else None, "paths": out[:25], "requests": self.req_count}

    def cacheable(self, method: str, path: str) -> bool:
        return method == "GET" and on("api_response_cache") and path.startswith(CACHED_PATHS)

    # ================================================================ pictures: thumb_cache_disk, responsive_images, webp_images
    def img_dir(self) -> str:
        base = os.path.dirname(os.path.abspath(self.hub.s.db_path)) if self.hub.s.db_path not in (":memory:", "") else "/tmp"
        d = os.path.join(base, "img_cache")
        os.makedirs(d, exist_ok=True)
        return d

    def sig(self, mid: int, kind: str) -> str:
        import hmac
        return hmac.new(self.hub.s.secret_key.encode(), f"img:{kind}:{mid}".encode(), hashlib.sha256).hexdigest()[:16]

    def card_images(self, c: dict, poster_path: str, backdrop_path: str) -> dict:
        """Cards point to our own cached copies (thumb_cache_disk), in a few widths (responsive_images)."""
        if not on("thumb_cache_disk") or on("phone_direct_images"):   # 2.34.0: pictures straight from TMDB to the phone
            return {}
        out = {}
        mid = c["id"]
        if poster_path:
            u = f"/api/img/{mid}/p?t={self.sig(mid, 'p')}"
            out["poster"] = u + "&w=342"
            if on("responsive_images"):
                out["poster_srcset"] = ", ".join(f"{u}&w={w} {w}w" for w in (154, 342, 500))
        if backdrop_path:
            out["backdrop"] = f"/api/img/{mid}/b?t={self.sig(mid, 'b')}&w=780"
        return out

    async def image(self, mid: int, kind: str, w: int, webp: bool) -> tuple[bytes, str] | None:
        from .movies.tmdb import img
        w = min(SIZES, key=lambda x: abs(x - w)) if w else 342
        fmt = "webp" if webp and on("webp_images") else "jpg"
        path = os.path.join(self.img_dir(), f"{mid}_{kind}_{w}.{fmt}")
        if os.path.exists(path):
            os.utime(path)                                       # cache_prune keeps what is used
            with open(path, "rb") as f:
                return f.read(), "image/webp" if fmt == "webp" else "image/jpeg"
        r = self.db.one("SELECT poster, backdrop FROM movies WHERE id=?", (mid,))
        if not r:
            return None
        src = r["poster"] if kind == "p" else r["backdrop"]
        if not src:
            return None
        url = img(src, f"w{w}") if not src.startswith("http") else src
        try:
            resp = await self.hub.router.client.get(url, timeout=20)
            if resp.status_code != 200:
                return None
            data = resp.content
        except Exception:  # noqa: BLE001
            return None
        if fmt == "webp":
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(data)).convert("RGB")
                out = io.BytesIO()
                im.save(out, "WEBP", quality=80, method=4)
                data = out.getvalue()
            except Exception:  # noqa: BLE001
                fmt = "jpg"
                path = path[:-4] + "jpg"
        with open(path, "wb") as f:
            f.write(data)
        return data, "image/webp" if fmt == "webp" else "image/jpeg"

    def prune(self, max_mb: int = 400, max_age_days: int = 45) -> dict:
        """cache_prune: the picture caches are kept under a size and an age; the least recently used go first."""
        mine = self.img_dir()
        base = os.path.dirname(mine)
        files = []
        for p in (mine, os.path.join(base, "thumbs"), os.path.join(base, "cover_cache")):
            if not os.path.isdir(p):
                continue
            for n in os.listdir(p):
                fp = os.path.join(p, n)
                try:
                    st = os.stat(fp)
                    files.append((st.st_mtime, st.st_size, fp))
                except OSError:
                    continue
        files.sort()
        total = sum(f[1] for f in files)
        removed = freed = 0
        now = time.time()
        for mt, size, fp in files:
            if total <= max_mb * 2**20 and now - mt < max_age_days * 86400:
                continue
            try:
                os.remove(fp)
                removed += 1
                freed += size
                total -= size
            except OSError:
                pass
        return {"removed": removed, "freed_mb": round(freed / 2**20, 1), "left_mb": round(total / 2**20, 1)}

    # ================================================================ telegram: flood guard, send queue, dedupe
    async def before_send(self, method: str) -> None:
        """tg_send_queue: at most ~25 messages a second over all chats (Telegram's global limit is 30)."""
        if not on("tg_send_queue") or not method.startswith(("send", "copy", "forward")):
            return
        now = time.monotonic()
        while len(self._send_times) >= 25 and now - self._send_times[0] < 1.0:
            await asyncio.sleep(1.0 - (now - self._send_times[0]) + 0.01)
            now = time.monotonic()
            while self._send_times and now - self._send_times[0] >= 1.0:
                self._send_times.popleft()
        self._send_times.append(time.monotonic())

    def flood_wait(self, retry_after: int) -> float | None:
        """telegram_flood_guard: how long to wait before one more try (None = give up now)."""
        if not on("telegram_flood_guard") or not retry_after or retry_after > 60:
            return None
        return float(retry_after) + 0.5

    def duplicate(self, update_id) -> bool:
        """webhook_dedupe: an update that was already handled (Telegram resends when the answer was slow)."""
        if not on("webhook_dedupe") or update_id is None:
            return False
        if update_id in self._seen_set:
            return True
        if len(self.seen_updates) == self.seen_updates.maxlen:
            self._seen_set.discard(self.seen_updates[0])
        self.seen_updates.append(update_id)
        self._seen_set.add(update_id)
        return False

    # ================================================================ jobs
    @staticmethod
    def mem_available_mb() -> float | None:
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / 1024
        except OSError:
            return None
        return None

    def disk_free(self) -> tuple[float, float]:
        """(free GB, free fraction) of the data disk."""
        p = os.path.dirname(os.path.abspath(self.hub.s.db_path)) if self.hub.s.db_path not in (":memory:", "") else "."
        while p and not os.path.exists(p) and os.path.dirname(p) != p:      # a folder not made yet: its disk
            p = os.path.dirname(p)
        du = shutil.disk_usage(p)
        return du.free / 2**30, du.free / du.total

    def admit(self, kind: str, heavy: bool) -> None:
        """Before a job starts: memory_guard, disk_guard, lite_mode_server. Raises ValueError with the reason.

        2.31.0: decided by the KIND of the job, not by `heavy` (a download from a link starts with heavy=False, so it
        used to pass every guard). Scans and the catalog only read: they are never stopped here."""
        if kind in ("sync", "catalog", "scan", "music"):
            return
        if on("memory_guard"):
            mb = self.mem_available_mb()
            limit = int(features.cfg("memory_guard", "min_mb", 200) or 200)
            if mb is not None and mb < limit:
                raise ValueError(f"🧠 השרת עמוס בזיכרון כרגע ({int(mb)}MB פנויים). נסו שוב בעוד כמה דקות.")
        if on("disk_guard") and kind in ("download", "video", "clip"):
            gb, frac = self.disk_free()
            if gb < 1 or frac < 0.03:
                raise ValueError("💾 הדיסק בשרת כמעט מלא. המנהל קיבל הודעה; נסו שוב אחר כך.")
        if on("lite_mode_server") and self.lite and kind in ("video", "download", "clip"):
            raise ValueError("🐢 השרת עמוס מאוד כרגע ועובר למצב קל. משימות כבדות יחזרו בעוד כמה דקות.")

    def kind_sem(self, kind: str) -> asyncio.Semaphore | None:
        """concurrency_limit: how many of each kind run together (the rest wait in line)."""
        if not on("concurrency_limit"):
            return None
        limits = {"download": int(features.cfg("concurrency_limit", "downloads", 2) or 2), "video": 1, "clip": 1,
                  "music_import": 1, "sync": int(features.cfg("concurrency_limit", "scans", 1) or 1)}
        n = limits.get(kind)
        if not n:
            return None
        s = self._sem.get(kind)
        if s is None or getattr(s, "_limit", None) != n:
            s = asyncio.Semaphore(n)
            s._limit = n                                    # type: ignore[attr-defined]
            self._sem[kind] = s
        return s

    @staticmethod
    def retryable(e: Exception) -> bool:
        """job_retry: network trouble (not a refusal) is worth another try."""
        import httpx
        if isinstance(e, (getattr(httpx, "TransportError", ConnectionError), ConnectionError, asyncio.TimeoutError, TimeoutError)):
            return True
        msg = str(getattr(e, "description", "") or e).lower()
        return any(x in msg for x in NET_ERRORS)

    async def run_with_retry(self, job, call):
        if not on("job_retry"):
            return await call()
        waits = [10, 30, 60]
        for i in range(len(waits) + 1):
            try:
                return await call()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                if i >= len(waits) or not self.retryable(e):
                    raise
                job.detail = f"🔁 תקלת רשת ({type(e).__name__}). מנסה שוב בעוד {waits[i]} שניות (ניסיון {i + 2}/{len(waits) + 1})"
                await asyncio.sleep(waits[i])

    def child_nice(self) -> None:
        """worker_split (partial): heavy child processes (ffmpeg, yt-dlp) run at a lower CPU priority than the bot."""
        if on("worker_split"):
            try:
                os.nice(10)
            except OSError:
                pass

    def check_load(self) -> bool | None:
        """lite_mode_server: on when the load stays above 2x the cores for ~5 minutes; off when it calms down. -> new state or None."""
        if not on("lite_mode_server"):
            if self.lite:
                self.lite = False
                return False
            return None
        try:
            load = os.getloadavg()[0] / max(1, os.cpu_count() or 1)
        except OSError:
            return None
        self._load_hist.append(load)
        if not self.lite and len(self._load_hist) >= 5 and min(list(self._load_hist)[-5:]) > 2.0:
            self.lite = True
            return True
        if self.lite and len(self._load_hist) >= 3 and max(list(self._load_hist)[-3:]) < 1.0:
            self.lite = False
            return False
        return None

    # ================================================================ files: auto_source_fallback, dead_file_check, sampled_file_check
    def alternatives(self, source_id: int) -> list[int]:
        """Other copies of the same file (same title, season and episode), the live ones first."""
        s = self.db.one("SELECT movie_id, season, episode, part FROM movie_sources WHERE id=?", (source_id,))
        if not s:
            return []
        dead = "COALESCE(dead,0), " if self._col("movie_sources", "dead") else ""
        rows = self.db.q(f"SELECT id FROM movie_sources WHERE movie_id=? AND season=? AND episode=? AND part=? AND id!=? "
                         f"ORDER BY {dead}src='lib' DESC, ts DESC", (s["movie_id"], s["season"], s["episode"], s["part"], source_id))
        return [r["id"] for r in rows]

    def _col(self, t: str, c: str) -> bool:
        return c in {r["name"] for r in self.db.q(f'PRAGMA table_info("{t}")')}

    def ensure_dead_col(self) -> None:
        if not self._col("movie_sources", "dead"):
            with self.db._lock:
                self.db.conn.execute("ALTER TABLE movie_sources ADD COLUMN dead INTEGER NOT NULL DEFAULT 0")
                self.db.conn.commit()

    async def check_sources(self, n: int) -> dict:
        """Asks the user account (MTProto) whether group messages still exist; deleted ones are marked dead."""
        tu = self.hub.tguser
        if not tu.configured():
            return {"checked": 0, "dead": 0}
        self.ensure_dead_col()
        cur = int(self.db.meta_get("perf:check_cursor", "0") or 0)
        rows = self.db.q("SELECT id, chat_id, msg_id FROM movie_sources WHERE src='grp' AND id>? ORDER BY id LIMIT ?", (cur, n))
        if not rows:
            self.db.meta_set("perf:check_cursor", "0")
            return {"checked": 0, "dead": 0, "wrapped": True}
        client = await tu.client()
        by_chat: dict[int, list] = collections.defaultdict(list)
        for r in rows:
            by_chat[r["chat_id"]].append(r)
        dead = 0
        for chat, rs in by_chat.items():
            try:
                msgs = await client.get_messages(chat, ids=[r["msg_id"] for r in rs])
            except Exception as e:  # noqa: BLE001
                log.info("file check %s: %s", chat, e)
                continue
            for r, m in zip(rs, msgs):
                if m is None:                                  # Telegram returns None for a deleted message
                    self.db.x("UPDATE movie_sources SET dead=1 WHERE id=?", (r["id"],), mark_dirty=False)
                    dead += 1
                else:
                    self.db.x("UPDATE movie_sources SET dead=0 WHERE id=? AND dead=1", (r["id"],), mark_dirty=False)
            await asyncio.sleep(1.5)
        self.db.meta_set("perf:check_cursor", str(rows[-1]["id"]))
        st = json.loads(self.db.meta_get("perf:check_stats", "") or "{}")
        st = {"checked": st.get("checked", 0) + len(rows), "dead": st.get("dead", 0) + dead, "ts": time.time()}
        self.db.meta_set("perf:check_stats", json.dumps(st))
        return {"checked": len(rows), "dead": dead}

    # ================================================================ backups: backup_compress
    def backup_bytes(self) -> tuple[bytes, str]:
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "b.db")
            self.db.snapshot(p)
            with open(p, "rb") as f:
                data = f.read()
        name = time.strftime("hub-backup-%Y%m%d-%H%M.db")
        if on("backup_compress"):
            return gzip.compress(data, 6), name + ".gz"
        return data, name

    # ================================================================ deps_check, startup_selfcheck, graceful_shutdown
    async def deps(self) -> dict:
        out = {"python": sys.version.split()[0], "python_ok": sys.version_info >= (3, 10), "outdated": [], "error": ""}
        try:
            p = await asyncio.create_subprocess_exec(sys.executable, "-m", "pip", "list", "--outdated", "--format=json", "--disable-pip-version-check",
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            so, se = await asyncio.wait_for(p.communicate(), 90)
            out["outdated"] = [{"name": x["name"], "have": x["version"], "latest": x["latest_version"]} for x in json.loads(so.decode() or "[]")]
        except Exception as e:  # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {e}"[:200]
        req = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "requirements.txt")
        try:
            want = {ln.split("==")[0].split(">=")[0].strip().lower() for ln in open(req) if ln.strip() and not ln.startswith("#")}
            out["outdated"] = [x for x in out["outdated"] if x["name"].lower() in want] + [x for x in out["outdated"] if x["name"].lower() not in want][:10]
        except OSError:
            pass
        return out

    async def selfcheck(self) -> str:
        from .doctor import static_checks
        bad = [c for c in static_checks(self.hub.s) if c[0] in ("bad", "warn")]
        gb, frac = self.disk_free()
        lines = [f"{'🔴' if c[0] == 'bad' else '🟡'} {c[1]}: {c[2]}" for c in bad[:8]]
        if frac < 0.1:
            lines.append(f"🟡 מקום בדיסק: {frac * 100:.0f}% ({gb:.1f}GB)")
        mb = self.mem_available_mb()
        if mb is not None and mb < 200:
            lines.append(f"🟡 זיכרון פנוי: {int(mb)}MB")
        from .version import APP_VERSION
        head = f"🚀 הבוט עלה (גרסה {APP_VERSION})."
        return head + ("\n" + "\n".join(lines) if lines else " הכל תקין ✅")

    def save_shutdown(self) -> int:
        J = getattr(self.hub, "jobs", None)
        if not J or not on("graceful_shutdown"):
            return 0
        running = [{"id": j.id, "kind": j.kind, "label": (j.title or j.label)[:60], "user": j.user_id, "detail": j.detail[:100]}
                   for j in J.items.values() if j.active]
        self.db.meta_set("perf:shutdown", json.dumps({"ts": time.time(), "jobs": running}, ensure_ascii=False))
        with self.db._lock:
            try:
                self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.db.conn.commit()
            except Exception:  # noqa: BLE001
                pass
        return len(running)

    def shutdown_report(self) -> str:
        raw = self.db.meta_get("perf:shutdown", "")
        if not raw:
            return ""
        self.db.meta_set("perf:shutdown", "")
        try:
            d = json.loads(raw)
        except ValueError:
            return ""
        if not d.get("jobs"):
            return ""
        lines = [f"• {j['kind']} #{j['id']}: {j['label']}" for j in d["jobs"]]
        return "♻️ לפני ההפעלה מחדש נעצרו משימות באמצע:\n" + "\n".join(lines) + "\nאפשר להפעיל אותן שוב."

    # ================================================================ status for the panel
    def status(self) -> dict:
        out = {"uptime": int(time.time() - self.started), "lite": self.lite}
        mb = self.mem_available_mb()
        if mb is not None:
            out["mem_free_mb"] = int(mb)
        try:
            gb, frac = self.disk_free()
            out["disk_free_gb"], out["disk_free_pct"] = round(gb, 1), round(frac * 100)
        except OSError:
            pass
        if on("latency_metrics"):
            out["latency"] = self.latency()
        if on("api_response_cache"):
            out["cache"] = {"items": len(self.cache.data), "hits": self.cache.hits, "misses": self.cache.misses}
        if on("slow_query_log"):
            out["slow"] = list(self.slow)[-30:][::-1]
        if on("dead_file_check") or on("sampled_file_check"):
            try:
                out["files"] = json.loads(self.db.meta_get("perf:check_stats", "") or "{}")
                if self._col("movie_sources", "dead"):
                    out["files"]["dead_now"] = self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE dead=1")["c"]
            except Exception:  # noqa: BLE001
                pass
        return out

    # ================================================================ 2.40.4 db_upkeep
    VACUUM_META = "db:vacuum:2.41.0"
    QUIET_HOURS = (3, 6)                    # Israel time: the one-time compaction runs only then

    def _db_size(self) -> int:
        p = self.hub.s.db_path
        if p in (":memory:", ""):
            return 0
        return sum(os.path.getsize(x) for x in (p, p + "-wal") if os.path.exists(x))

    def _quiet_now(self) -> bool:
        from .adv import _now_il
        return self.QUIET_HOURS[0] <= _now_il().hour < self.QUIET_HOURS[1]

    def _optimize(self) -> None:
        with self.db._lock:
            self.db.conn.commit()
            self.db.conn.execute("PRAGMA optimize")
            self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def _vacuum(self) -> None:
        with self.db._lock:
            self.db.conn.commit()
            self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.conn.execute("VACUUM")
            self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    async def _say(self, text: str) -> None:
        v = getattr(self.hub, "vault", None)
        try:
            if v is not None and v.ready():
                await v.news(text, key="dbupkeep")
            else:
                await self.hub.notify_admins(text)
        except Exception:  # noqa: BLE001
            pass

    async def db_upkeep(self, force: bool = False) -> dict:
        """Every day: PRAGMA optimize and a WAL checkpoint (both quick). Once, after 2.40.5 cleaned the
        group chatter (slim.py): VACUUM, so the freed space really goes back to the disk - only in the quiet hours (03:00-06:00) and only when
        the disk has room for a copy of the database. The bot pauses for those few minutes (it says so in 📣)."""
        out = {"optimized": False, "vacuumed": False}
        if force or self.db.meta_get("db:optimize_day", "") != features.today():
            self.db.meta_set("db:optimize_day", features.today())
            await asyncio.to_thread(self._optimize)
            out["optimized"] = True
        if self.db.meta_get(self.VACUUM_META, "") or self.hub.s.db_path in (":memory:", ""):
            return out
        if on("chat_text_cleanup") and not self.db.meta_get("slim:first_done", ""):
            return out                                       # 2.40.5: first the cleaning, then one compaction
        pc = getattr(self.hub, "placed", None)
        if pc is not None and pc.on() and not self.db.meta_get("placed:first_done", ""):
            return out                                       # 2.41.0: and the records of placed files
        if not (force or self._quiet_now()):
            return out
        size = self._db_size()
        gb, _frac = self.disk_free()
        if gb * 2**30 < size * 1.2 + 2**30:
            if self.db.meta_get("db:vacuum_warned", "") != features.today():
                self.db.meta_set("db:vacuum_warned", features.today())
                await self._say(f"🗜 דחיסת מסד הנתונים נדחתה: אין מספיק מקום פנוי בדיסק ({gb:.1f}GB) לעותק זמני של "
                                f"{size / 2**30:.1f}GB. אנסה שוב מחר בלילה.")
            return out
        await self._say(f"🗜 דוחס את מסד הנתונים ({size / 2**30:.2f}GB) כדי שהמקום שהתפנה יחזור לדיסק. הבוט ייעצר לכמה דקות.")
        t0 = time.time()
        await asyncio.to_thread(self._vacuum)
        after = self._db_size()
        self.db.meta_set(self.VACUUM_META, str(time.time()))
        await self._say(f"✅ מסד הנתונים נדחס: {size / 2**30:.2f}GB ← {after / 2**30:.2f}GB "
                        f"(התפנו {(size - after) / 2**20:,.0f}MB, לקח {int(time.time() - t0)} שניות).")
        out["vacuumed"] = True
        out["before"], out["after"] = size, after
        return out

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(90 if on("startup_stagger") else 30)
        if on("startup_selfcheck"):
            try:
                await self.hub.notify_admins(await self.selfcheck())
            except Exception as e:  # noqa: BLE001
                log.warning("selfcheck: %s", e)
        rep = self.shutdown_report()
        if rep:
            await self.hub.notify_admins(rep)
        tick = 0
        while True:
            try:
                state = self.check_load()
                if state is True:
                    await self.hub.notify_admins("🐢 השרת עמוס מאוד: עברתי למצב קל (משימות כבדות מושהות).")
                elif state is False:
                    await self.hub.notify_admins("✅ העומס ירד, חוזרים למצב רגיל.")
                if tick % 6 == 0 and on("disk_guard"):
                    gb, frac = self.disk_free()
                    if (frac < 0.1 or gb < 2) and self.db.meta_get("perf:disk_warned", "") != features.today():
                        self.db.meta_set("perf:disk_warned", features.today())
                        await self.hub.notify_admins(f"💾 הדיסק מתמלא: נשארו {gb:.1f}GB ({frac * 100:.0f}%). הורדות חדשות ייעצרו מתחת ל-1GB.")
                if on("dead_file_check") and tick % 2 == 0:
                    await self.check_sources(20)
                if on("sampled_file_check") and self.db.meta_get("perf:sample_day", "") != features.today():
                    self.db.meta_set("perf:sample_day", features.today())
                    total = self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE src='grp'")["c"]
                    if total:
                        await self.check_sources(max(10, total // 100))
                if on("cache_prune") and self.db.meta_get("perf:prune_day", "") != features.today():
                    self.db.meta_set("perf:prune_day", features.today())
                    r = await asyncio.to_thread(self.prune)
                    if r["removed"]:
                        log.info("cache prune: %s", r)
                if on("tmp_cleanup_often") and tick % 3 == 0:
                    from . import tmpclean
                    await asyncio.to_thread(tmpclean.sweep, self.hub.s, 3600)
                if on("db_upkeep"):
                    await self.db_upkeep()
            except Exception as e:  # noqa: BLE001
                log.warning("perf loop: %s", e)
            tick += 1
            await asyncio.sleep(300)
