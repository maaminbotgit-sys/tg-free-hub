"""Wave 8 part B (2.21.0): performance and infrastructure."""
import asyncio
import gzip
import json
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.perf import ResponseCache  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave8b_keys.txt"), encoding="utf-8").read().split()


def run(c):
    return asyncio.run(c)


class PerfTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.p = self.hub.perf
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)

    def test_all_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    def test_tune_db_indexes_and_fts(self):
        done = self.p.tune_db()
        self.assertIn("idx_sent_ts", done)
        names = {r["name"] for r in self.db.q("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("idx_users_last", names)
        # an old database: the FTS trigger fires on every update -> replaced by one that checks the names really changed
        with self.db._lock:
            self.db.conn.execute("DROP TRIGGER movies_au")
            self.db.conn.execute("CREATE TRIGGER movies_au AFTER UPDATE ON movies BEGIN SELECT 1; END")
        self.assertIn("fts", self.p.tune_db())
        sql = self.db.one("SELECT sql FROM sqlite_master WHERE name='movies_au'")["sql"]
        self.assertIn("WHEN", sql)
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:x','movie','ישן',?)", (time.time(),))
        self.db.x("UPDATE movies SET title='חדש' WHERE id=?", (mid,))
        self.assertEqual(self.db.one("SELECT rowid FROM movies_fts WHERE movies_fts MATCH 'חדש'")["rowid"], mid)

    def test_slow_query_hook(self):
        self.p.query_hook("SELECT 1", 0.1)
        self.p.query_hook("SELECT * FROM big", 0.8)
        self.assertEqual(len(self.p.slow), 1)
        self.assertEqual(self.p.slow[0]["ms"], 800)
        self.assertEqual(self.db.on_query, self.p.query_hook)

    def test_response_cache(self):
        c = ResponseCache(ttl=0.2)
        k = c.key("/api/movies/browse", "q=a", "tok")
        self.assertNotEqual(k, c.key("/api/movies/browse", "q=a", "other user"))
        self.assertIsNone(c.get(k))
        c.put(k, 200, b"{}", "application/json")
        self.assertEqual(c.get(k), (200, b"{}", "application/json"))
        time.sleep(0.25)
        self.assertIsNone(c.get(k))
        c.put(k, 500, b"x", "")
        self.assertIsNone(c.get(k))
        self.assertTrue(self.p.cacheable("GET", "/api/movies/browse"))
        self.assertFalse(self.p.cacheable("POST", "/api/movies/browse"))
        self.assertFalse(self.p.cacheable("GET", "/api/me"))

    def test_latency(self):
        for ms in (10, 20, 30):
            self.p.record_latency("/api/movies/item/55", ms)
        lat = self.p.latency()
        self.assertEqual(lat["paths"][0]["path"], "/api/movies/item/{id}")
        self.assertEqual(lat["avg"], 20.0)

    def test_dedupe_and_flood(self):
        self.assertFalse(self.p.duplicate(1))
        self.assertTrue(self.p.duplicate(1))
        self.assertFalse(self.p.duplicate(2))
        self.assertEqual(self.p.flood_wait(3), 3.5)
        self.assertIsNone(self.p.flood_wait(500))

    def test_tg_flood_guard_retries_once(self):
        from app.telegram import TG
        answers = [{"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 0.01}},
                   {"ok": True, "result": {"message_id": 7}}]

        class C:
            async def post(self, url, json=None, timeout=None):
                return SimpleNamespace(json=lambda: answers.pop(0))
        tg = TG("1:T", C())
        tg.perf = self.p
        self.p.flood_wait = lambda ra: 0.01
        self.assertEqual(run(tg.call("sendMessage", chat_id=1, text="x")), {"message_id": 7})
        answers[:] = [{"ok": False, "error_code": 429, "description": "flood", "parameters": {"retry_after": 999}}]
        self.p.flood_wait = lambda ra: None
        with self.assertRaises(TGError):
            run(tg.call("sendMessage", chat_id=1, text="x"))

    def test_send_queue_rate(self):
        async def go():
            t0 = time.monotonic()
            for _ in range(30):
                await self.p.before_send("sendMessage")
            return time.monotonic() - t0
        self.assertGreater(run(go()), 0.15)                    # 30 sends can not all go in the same second

    def test_admit_guards(self):
        self.p.mem_available_mb = lambda: 50
        with self.assertRaises(ValueError):
            self.p.admit("download", True)
        self.p.admit("sync", True)                             # scans are never stopped by this
        self.p.mem_available_mb = lambda: 4000
        self.p.disk_free = lambda: (0.5, 0.01)
        with self.assertRaises(ValueError):
            self.p.admit("download", True)
        self.p.disk_free = lambda: (50, 0.5)
        self.p.lite = True
        with self.assertRaises(ValueError):
            self.p.admit("video", True)
        self.p.lite = False
        self.p.admit("video", True)

    def test_jobs_refused_when_memory_low(self):
        from app.jobs import JobError
        self.p.mem_available_mb = lambda: 10
        with self.assertRaises(JobError):
            self.hub.jobs.start_download(5, "https://example.com/x.mp4")

    def test_job_retry(self):
        calls = []

        async def flaky():
            calls.append(1)
            if len(calls) < 2:
                raise ConnectionError("boom")
            return "ok"
        job = SimpleNamespace(detail="")

        async def go():
            orig = asyncio.sleep

            async def fast(s):
                await orig(0)
            asyncio.sleep = fast
            try:
                return await self.p.run_with_retry(job, flaky)
            finally:
                asyncio.sleep = orig
        self.assertEqual(run(go()), "ok")
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.p.retryable(ValueError("bad input")))

    def test_concurrency_sem(self):
        s = self.p.kind_sem("download")
        self.assertEqual(s._limit, 2)
        self.assertIsNone(self.p.kind_sem("catalog"))

    def test_lite_mode(self):
        import app.perf as P
        orig = os.getloadavg
        try:
            P.os.getloadavg = lambda: (99.0, 0, 0)
            states = [self.p.check_load() for _ in range(5)]
            self.assertEqual(states[-1], True)
            P.os.getloadavg = lambda: (0.0, 0, 0)
            states = [self.p.check_load() for _ in range(3)]
            self.assertEqual(states[-1], False)
        finally:
            P.os.getloadavg = orig

    def test_source_fallback(self):
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','א',?)", (time.time(),))
        a = self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id) VALUES(?,'g:1:1','grp',1,1)", (mid,))
        b = self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id) VALUES(?,'g:2:2','grp',2,2)", (mid,))
        self.assertEqual(self.p.alternatives(a), [b])
        tried = []

        async def send(sid, uid):
            tried.append(sid)
            if sid == a:
                raise TGError("copyMessage", "Bad Request: message to copy not found", 400)
            return "file.mkv"
        self.hub.movies._send = send
        self.assertEqual(run(self.hub.movies.send(a, 5)), "file.mkv")
        self.assertEqual(tried, [a, b])
        self.assertEqual(self.db.one("SELECT dead FROM movie_sources WHERE id=?", (a,))["dead"], 1)
        item = self.hub.movies.item(mid)
        self.assertEqual([s["id"] for s in item["sources"]], [b, a])           # the deleted copy goes last
        self.assertIn("נמחק", item["sources"][1]["where"])

        async def blocked(sid, uid):
            raise TGError("copyMessage", "Forbidden: bot was blocked by the user", 403)
        self.hub.movies._send = blocked
        with self.assertRaises(TGError):
            run(self.hub.movies.send(b, 5))                                     # no point trying other copies

    def test_check_sources(self):
        mid = self.db.x("INSERT INTO movies(key,type,title,added) VALUES('movie:a','movie','א',?)", (time.time(),))
        ids = [self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id) VALUES(?,?,'grp',-100,?)", (mid, f"g:{i}", i)) for i in (1, 2)]

        class Client:
            async def get_messages(self, chat, ids=None):
                return [None if i == 2 else SimpleNamespace(id=i) for i in ids]

        async def client():
            return Client()
        self.hub.tguser.configured = lambda: True
        self.hub.tguser.client = client

        async def go():
            orig = asyncio.sleep

            async def fast(s):
                await orig(0)
            asyncio.sleep = fast
            try:
                return await self.p.check_sources(10)
            finally:
                asyncio.sleep = orig
        self.assertEqual(run(go()), {"checked": 2, "dead": 1})
        self.assertEqual(self.db.one("SELECT dead FROM movie_sources WHERE id=?", (ids[1],))["dead"], 1)

    def test_card_images(self):
        self.hub.core.reg.set_many(["phone_direct_images"], "off", 1)        # 2.34.0: on = straight from TMDB to the phone
        mid = self.db.x("INSERT INTO movies(key,type,title,poster,backdrop,added) VALUES('movie:a','movie','א','/p.jpg','/b.jpg',?)", (time.time(),))
        c = self.hub.movies.cards([self.db.one("SELECT * FROM movies WHERE id=?", (mid,))])[0]
        self.assertTrue(c["poster"].startswith(f"/api/img/{mid}/p?t="))
        self.assertIn("154w", c["poster_srcset"])
        self.hub.core.reg.set_many(["thumb_cache_disk"], "off", 1)
        c = self.hub.movies.cards([self.db.one("SELECT * FROM movies WHERE id=?", (mid,))])[0]
        self.assertTrue(c["poster"].startswith("https://image.tmdb.org"))

    def test_image_cache_and_webp(self):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (20, 30), (200, 10, 10)).save(buf, "JPEG")
        jpg = buf.getvalue()
        mid = self.db.x("INSERT INTO movies(key,type,title,poster,added) VALUES('movie:a','movie','א','/p.jpg',?)", (time.time(),))
        got = []

        async def get(url, timeout=None):
            got.append(url)
            return SimpleNamespace(status_code=200, content=jpg)
        self.hub.router.client.get = get
        d = tempfile.mkdtemp()
        self.p.img_dir = lambda: d
        data, ct = run(self.p.image(mid, "p", 300, True))
        self.assertEqual(ct, "image/webp")
        self.assertIn("/w342/", got[0])
        run(self.p.image(mid, "p", 300, True))
        self.assertEqual(len(got), 1)                                              # second time from the disk
        r = self.p.prune(max_mb=0, max_age_days=0)
        self.assertGreaterEqual(r["removed"], 1)

    def test_backup_compress_and_restore(self):
        data, name = self.p.backup_bytes()
        self.assertTrue(name.endswith(".db.gz"))
        self.assertEqual(data[:2], b"\x1f\x8b")
        d = tempfile.mkdtemp()
        p = os.path.join(d, "b.db.gz")
        with open(p, "wb") as f:
            f.write(data)
        self.db.restore_from(p)                                                  # a gzipped backup restores
        self.hub.core.reg.set_many(["backup_compress"], "off", 1)
        data, name = self.p.backup_bytes()
        self.assertTrue(name.endswith(".db"))
        self.assertEqual(gzip.compress(b"")[:2], b"\x1f\x8b")

    def test_shutdown_report(self):
        from app.jobs import Job
        j = Job(3, "download", 5, "https://x")
        j.status = "running"
        self.hub.jobs.items[3] = j
        self.assertEqual(self.p.save_shutdown(), 1)
        rep = self.p.shutdown_report()
        self.assertIn("download #3", rep)
        self.assertEqual(self.p.shutdown_report(), "")

    def test_selfcheck_text(self):
        txt = run(self.p.selfcheck())
        self.assertIn("הבוט עלה", txt)

    def test_webhook_dedupe_in_bot(self):
        from app.bot import Bot
        bot = Bot(self.hub)
        seen = []

        async def on_message(m):
            seen.append(m)
        bot.on_message = on_message
        upd = {"update_id": 77, "message": {"chat": {"id": 5, "type": "private"}, "from": {"id": 5}, "text": "hi", "message_id": 1}}
        run(bot.handle(upd))
        run(bot.handle(upd))
        self.assertEqual(len(seen), 1)

    def test_asgi_cache_and_latency(self):
        from app.perf_web import PerfASGI
        hits = []

        async def inner(scope, receive, send):
            hits.append(scope["path"])
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"n":1}'})
        mw = PerfASGI(inner)
        app = SimpleNamespace(state=SimpleNamespace(hub=self.hub))
        out = []

        async def send(m):
            out.append(m)

        async def go(method="GET", path="/api/movies/browse"):
            await mw({"type": "http", "app": app, "method": method, "path": path, "query_string": b"q=a", "headers": [(b"authorization", b"Bearer x")]},
                     None, send)
        run(go())
        run(go())
        self.assertEqual(len(hits), 1)                                           # the second answer came from the cache
        self.assertEqual(out[-1]["body"], b'{"n":1}')
        run(go("POST", "/api/movies/mark"))
        run(go())
        self.assertEqual(hits.count("/api/movies/browse"), 2)                    # a change cleared it
        self.assertTrue(self.p.latency()["paths"])

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        owner = {"id": 1, "is_admin": True}
        st, r = call(app, "GET", "/api/admin/perf", user=owner)
        self.assertEqual(st, 200)
        self.assertTrue(r["on"]["sqlite_wal"])
        self.assertEqual(call(app, "GET", "/api/img/1/p?t=bad", user=owner)[0], 403)
        self.assertEqual(call(app, "POST", "/api/admin/perf/prune", user=owner)[0], 200)
        self.assertEqual(json.loads(json.dumps(call(app, "POST", "/api/admin/perf/tune", user=owner)[1]))["done"][0:1] != [], True)


if __name__ == "__main__":
    unittest.main()
