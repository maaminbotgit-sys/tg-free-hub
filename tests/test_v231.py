"""2.31.0: fixes and infrastructure - links, Spotify via YouTube, Hebrew errors, guards, media scans in parallel,
the home rows, 2GB uploads with Telethon, the storage group, the governor, restricted content, visible genres."""
import asyncio
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import errors_he, features  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.jobs import Job, JobError  # noqa: E402
from app.media import mtproto, net, probe  # noqa: E402
from app.music import resolve  # noqa: E402
from app.restrict import ADULT, ADULT_GENRE, ASIA, MINOR, as_viewer, region_of, text_flags  # noqa: E402
from app.tguser.governor import Governor, GovernorHalted  # noqa: E402
from app.vault import decrypt_backup, encrypt_backup, route  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


def run(c):
    return asyncio.run(c)


def add_movie(db, title, gid=None, rflags=0, region="", chat=-1001, ts=0):
    db.x("INSERT INTO movies(key,type,title,added,n_sources,rflags,region) VALUES(?,?,?,?,1,?,?)",
         (f"movie:{title}", "movie", title, time.time(), rflags, region))
    mid = db.one("SELECT id FROM movies WHERE key=?", (f"movie:{title}",))["id"]
    db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,ts) VALUES(?,?,?,?,?,?,?)",
         (mid, f"g:{chat}:{mid}", "grp", chat, mid, title + ".mkv", ts or time.time()))
    if gid:
        db.x("INSERT INTO movie_genres(movie_id, genre) VALUES(?,?)", (mid, gid))
    return mid


# ---------------------------------------------------------------------------------------------- Hebrew errors
class ErrorsTests(unittest.TestCase):
    def test_drm_and_tool_errors_become_hebrew(self):
        he = errors_he.friendly("python3 failed: ERROR: [DRM] This video is DRM protected", "dl")
        self.assertIn("DRM", he)
        self.assertNotIn("python", he.lower())
        self.assertTrue(errors_he.is_hebrew(he))
        self.assertEqual(errors_he.friendly("ההורדות כבויות בשרת הזה."), "ההורדות כבויות בשרת הזה.")
        self.assertIn("הסרטון פרטי", errors_he.friendly("ERROR: [youtube] abc: Private video"))
        self.assertTrue(errors_he.is_hebrew(errors_he.friendly("Traceback (most recent call last): KeyError: 'x'")))
        self.assertTrue(errors_he.recent())                     # the raw text is kept for the admin

    def test_job_failure_reaches_user_in_hebrew(self):
        hub = make_hub()
        from app.media.common import MediaError

        async def go():
            async def boom(j, d):
                raise MediaError("python failed: ERROR: [DRM] protected")
            job = hub.jobs._start("download", 2, "https://open.spotify.com/track/x", boom, heavy=False)
            await job.task
            return job
        job = run(go())
        self.assertEqual(job.status, "failed")
        self.assertTrue(errors_he.is_hebrew(job.result), job.result)
        self.assertNotIn("python", job.result)


# ---------------------------------------------------------------------------------------------- failed links
class FailedLinksTests(unittest.TestCase):
    def test_one_row_with_a_counter(self):
        hub = make_hub()
        jobs = hub.jobs
        for i in range(5):
            jobs._n += 1
            j = Job(jobs._n, "download", 2, "https://example.com/v [720p]")
            j.status, j.detail, j.fn = "failed", "python failed: HTTP Error 404: Not Found", (lambda a, b: None)
            jobs.items[j.id] = j
        fr = jobs.list_frame(2)
        self.assertEqual(fr.text.count("https://example.com/v"), 1)
        self.assertIn("× 5 ניסיונות", fr.text)
        self.assertIn("404", fr.text)                           # the last error, in Hebrew
        self.assertNotIn("python", fr.text)
        self.assertTrue(any("🔁" in b["text"] for row in fr.rows for b in row))
        self.assertEqual(jobs.list(2)[0]["tries"], 5)
        hub.core.reg.set_state("failed_links_grouped", "off", 1)
        self.assertEqual(jobs.list_frame(2).text.count("https://example.com/v"), 5)


# ---------------------------------------------------------------------------------------------- guards
class GuardTests(unittest.TestCase):
    def test_download_is_stopped_when_the_disk_is_full(self):
        hub = make_hub(enable_downloads=True)
        self.assertTrue(features.on("disk_guard"))
        hub.perf.disk_free = lambda: (0.2, 0.01)
        from unittest import mock

        async def no_download(*a, **k):
            return None
        hub.jobs._do_download = no_download                      # never a real download in a test
        with mock.patch.object(net, "check_url", lambda url, allow_private=False: url):
            with self.assertRaises(JobError) as e:
                run(self._start(hub))
            self.assertIn("הדיסק", str(e.exception))
            hub.perf.disk_free = lambda: (50, 0.5)
            job = run(self._start(hub))
        self.assertEqual(job.kind, "download")

    async def _start(self, hub):
        return hub.jobs.start_download(1, "https://example.com/x.mp4")

    def test_scans_are_never_stopped(self):
        hub = make_hub()
        hub.perf.disk_free = lambda: (0.1, 0.001)
        hub.perf.admit("scan", False)                          # no exception
        with self.assertRaises(ValueError):
            hub.perf.admit("download", False)                  # heavy=False does not skip the guard any more


# ---------------------------------------------------------------------------------------------- music links
class MusicLinkTests(unittest.TestCase):
    def test_parse_all_three(self):
        self.assertEqual(resolve.parse("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")["source"], "spotify")
        self.assertEqual(resolve.parse("https://www.deezer.com/track/3135556")["kind"], "track")
        a = resolve.parse("https://music.apple.com/il/album/some-album/1440857781?i=1440858231")
        self.assertEqual((a["source"], a["kind"], a["id"]), ("apple", "track", "1440858231"))
        self.assertEqual(resolve.parse("https://music.apple.com/us/album/x/123")["kind"], "album")

    def test_youtube_by_length(self):
        async def search(q):
            return [{"id": "LIVE1234567", "title": "Song (Live)", "channel": "x", "duration": 240},
                    {"id": "GOOD1234567", "title": "Artist - Song", "channel": "Artist - Topic", "duration": 201},
                    {"id": "LONG1234567", "title": "Artist - Song", "channel": "y", "duration": 320}]
        best = run(resolve.youtube_for({"title": "Song", "artist": "Artist", "duration": 200}, search))
        self.assertEqual(best["id"], "GOOD1234567")

    def test_apple_lookup(self):
        class H:
            async def get(self, url, timeout=20):
                self.url = url
                return SimpleNamespace(json=lambda: {"results": [
                    {"wrapperType": "collection", "collectionName": "Album"},
                    {"wrapperType": "track", "trackName": "Song", "artistName": "Artist", "trackTimeMillis": 201000,
                     "collectionName": "Album", "artworkUrl100": "https://x/100x100bb.jpg"}]})
        out = run(resolve.apple(H(), "track", "1440858231"))
        self.assertEqual(out["tracks"][0], {"title": "Song", "artist": "Artist", "album": "Album", "duration": 201,
                                            "cover": "https://x/600x600bb.jpg"})


# ---------------------------------------------------------------------------------------------- link probe
INFO = {"title": "Clip", "duration": 100, "subtitles": {"he": [], "en": []}, "automatic_captions": {"fr": []},
        "formats": [
            {"format_id": "140", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 129.5, "ext": "m4a", "filesize": 1600000},
            {"format_id": "251", "vcodec": "none", "acodec": "opus", "abr": 160, "ext": "webm", "filesize": 2000000},
            {"format_id": "137", "vcodec": "avc1.640028", "acodec": "none", "height": 1080, "ext": "mp4", "filesize": 40000000},
            {"format_id": "248", "vcodec": "vp9", "acodec": "none", "height": 1080, "ext": "webm", "filesize": 30000000},
            {"format_id": "22", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "ext": "mp4", "filesize": 20000000}]}


class ProbeTests(unittest.TestCase):
    def test_only_what_exists(self):
        s = probe.summarize(INFO)
        self.assertEqual([v["height"] for v in s["videos"]], [1080, 720])
        self.assertEqual(s["videos"][0]["fmt"], "137")                 # mp4 / avc first: plays everywhere
        self.assertEqual(s["videos"][0]["size"], 40000000 + 2000000)   # + the best audio
        self.assertTrue(s["videos"][1]["muxed"])
        self.assertEqual([a["fmt"] for a in s["audios"]], ["251", "140"])
        self.assertEqual(probe.audio_label(s["audios"][0]), "Opus 160k")
        self.assertEqual(s["subs"], ["en", "he"])
        self.assertEqual(s["auto_subs"], ["fr"])

    def test_format_id_download_args_and_key(self):
        self.assertEqual(net.format_id_args("251", True), ["-f", "251", "-x"])
        self.assertIn("137+bestaudio[ext=m4a]/137+bestaudio/137", net.format_id_args("137", False))
        self.assertNotEqual(net.link_key("https://youtu.be/XGtSJyjF8CA", True, fmt_id="251"),
                            net.link_key("https://youtu.be/XGtSJyjF8CA", True, fmt_id="140"))


class LinkFlowTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub(enable_downloads=True)
        self.bot = Bot(self.hub)

    def msg(self, uid, text, mid=10):
        return {"update_id": mid, "message": {"message_id": mid, "chat": {"id": uid, "type": "private"},
                                              "from": {"id": uid}, "text": text}}

    def test_link_without_command_gets_a_question(self):
        run(self.bot.handle(self.msg(2, "https://www.youtube.com/watch?v=XGtSJyjF8CA")))
        chat, text, kw = self.hub.tg.sent[-1]
        self.assertIn("להוריד?", text)
        labels = [b["text"] for row in kw["reply_markup"]["inline_keyboard"] for b in row]
        self.assertTrue(any("כן" in x for x in labels) and any("לא" in x for x in labels))
        self.assertTrue(any("בדיקת איכויות" in x for x in labels))

    def test_kinds(self):
        from app.linkflow import kind_of
        self.assertEqual(kind_of("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"), "music")
        self.assertEqual(kind_of("https://t.me/+AbCdEf123"), "tg_group")
        self.assertEqual(kind_of("https://t.me/somegroup"), "tg_group")
        self.assertEqual(kind_of("https://t.me/somegroup/123"), "tg_post")
        self.assertEqual(kind_of("https://www.imdb.com/title/tt0111161/"), "title")
        self.assertEqual(kind_of("https://www.themoviedb.org/movie/278"), "title")
        self.assertEqual(kind_of("https://vimeo.com/123"), "media")

    def test_yes_shows_only_existing_qualities(self):
        import app.media.probe as pm

        async def fake_probe(url):
            return pm.summarize(INFO)
        pm.probe = fake_probe
        try:
            run(self.bot.handle(self.msg(1, "https://www.youtube.com/watch?v=XGtSJyjF8CA")))
            tok = next(iter(self.bot.links.items))
            run(self.bot.links.on_callback(1, 1, f"lk:y:{tok}", None))
        finally:
            import importlib
            importlib.reload(pm)
        texts = [t for _c, t, _k in self.hub.tg.sent] + [p.get("text", "") for m, p in self.hub.tg.calls if m == "sendMessage"]
        kb = [kw.get("reply_markup") for _c, _t, kw in self.hub.tg.sent if kw.get("reply_markup")]
        labels = [b["text"] for k in kb for row in k["inline_keyboard"] for b in row]
        self.assertTrue(any("1080p" in x for x in labels))
        self.assertTrue(any("720p" in x for x in labels))
        self.assertFalse(any("480p" in x for x in labels))               # not in the link
        self.assertTrue(any("Opus 160k" in x and "מקורי" in x for x in labels))
        self.assertTrue(any("המרה ל-MP3" in x for x in labels))
        self.assertTrue(any("כתוביות" in t for t in texts))

    def test_spotify_link_downloads_from_youtube(self):
        started = {}

        async def tracks(music, link):
            return {"title": "", "cover": "", "tracks": [{"title": "Song", "artist": "Artist", "duration": 201, "album": "", "cover": ""}]}

        async def yt(t, search=None):
            return {"id": "GOOD1234567", "title": "Artist - Song", "duration": 201}

        async def fake_probe(url):
            started["probed"] = url
            return probe.summarize(INFO)
        import app.linkflow as lf
        import app.media.probe as pm
        orig = (resolve.tracks_of, resolve.youtube_for, pm.probe)
        resolve.tracks_of, resolve.youtube_for, pm.probe = tracks, yt, fake_probe
        self.hub.jobs.start_download = lambda uid, url, audio=False, **kw: started.update(url=url, audio=audio, **kw)
        try:
            run(self.bot.handle(self.msg(2, "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")))
            tok = next(iter(self.bot.links.items))
            run(self.bot.links.on_callback(2, 2, f"lk:y:{tok}", None))
            tok2 = [k for k, v in self.bot.links.items.items() if v.get("yt_url")][0]
            run(self.bot.links.on_callback(2, 2, f"lk:a:{tok2}:0", None))
        finally:
            resolve.tracks_of, resolve.youtube_for, pm.probe = orig
        self.assertEqual(started["url"], "https://www.youtube.com/watch?v=GOOD1234567")
        self.assertTrue(started["audio"])
        self.assertEqual(started["fmt_id"], "251")
        self.assertEqual(started["meta"]["artist"], "Artist")
        _ = lf


# ---------------------------------------------------------------------------------------------- media scans
class MediaScanTests(unittest.TestCase):
    def test_parallel_lane_size(self):
        hub = make_hub()
        self.assertEqual(hub.jobs.lane_size("scan"), 4)                     # 2.39.0: 4 by default
        hub.features.set_cfg("scan_parallel", n=5)
        self.assertEqual(hub.jobs.lane_size("scan"), 5)
        self.assertEqual(hub.jobs.lane_size("sync"), 1)

    def test_two_groups_scan_together(self):
        hub = make_hub()
        hub.tguser.configured = lambda: True
        running = []
        peak = [0]

        async def scan_media(cid, progress=None, sleep=None):
            running.append(cid)
            peak[0] = max(peak[0], len(running))
            await asyncio.sleep(0.05)
            running.remove(cid)
            return 0
        hub.tguser.scan_media = scan_media
        from app.tguser import store
        store.upsert_group(hub.db, -1001, "A")
        store.upsert_group(hub.db, -1002, "B")

        async def build_async(full=False):
            return {}
        hub.movies.build_async = build_async

        async def go():
            a = hub.jobs.start_media_scan(1, -1001)
            b = hub.jobs.start_media_scan(1, -1002)
            await asyncio.gather(a.task, b.task)
            return a, b
        a, b = run(go())
        self.assertEqual((a.status, b.status), ("done", "done"))
        self.assertEqual(peak[0], 2)


# ---------------------------------------------------------------------------------------------- home rows
class HomeRowsTests(unittest.TestCase):
    def test_rows_by_group_time_and_no_repeats(self):
        hub = make_hub()
        db = hub.db
        now = time.time()
        shared = [add_movie(db, f"shared{i}", chat=-1001, ts=now - i) for i in range(4)]
        for i, mid in enumerate(shared):          # the same titles are in group B too, posted there long ago
            db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,ts) VALUES(?,?,?,?,?,?,?)",
                 (mid, f"g:-1002:{mid}", "grp", -1002, mid, "x.mkv", now - 10000 - i))
        own = [add_movie(db, f"b{i}", chat=-1002, ts=now - 100 - i) for i in range(4)]
        only_a = [add_movie(db, f"a{i}", chat=-1001, ts=now - 50 - i) for i in range(3)]
        from app.tguser import store
        store.upsert_group(db, -1001, "A")
        store.upsert_group(db, -1002, "B")
        h = hub.movies._home()
        rows = {r["id"]: [c["id"] for c in r["items"]] for r in h["rows"] if r["kind"] == "group"}
        a, b = rows.get("c:-1001", []), rows.get("c:-1002", [])
        self.assertTrue(a and b)
        self.assertFalse(set(a) & set(b))                       # nothing twice
        self.assertEqual(b[:4], own)                            # by when group B posted (its shared files are old there)
        self.assertEqual(set(a), set(only_a))


# ---------------------------------------------------------------------------------------------- Telethon 2GB
class FakeBotClient:
    def __init__(self, saved=""):
        self.saved, self.sent, self.started = saved, [], False
        self.session = SimpleNamespace(save=lambda: "SESSION-STRING")

    async def start(self, bot_token=None):
        self.started = bot_token

    async def get_input_entity(self, cid):
        return ("peer", cid)

    async def send_file(self, ent, path, **kw):
        self.sent.append((ent, os.path.getsize(path), kw))
        return SimpleNamespace(id=77, file=SimpleNamespace(id=5, name=os.path.basename(path), size=os.path.getsize(path),
                                                           mime_type="video/mp4"), media=None)


class MTProtoTests(unittest.TestCase):
    def test_300mb_is_one_file(self):
        hub = make_hub()
        store = {}
        fake = FakeBotClient()
        mtproto.install(lambda s: fake, (lambda: store.get("s", ""), lambda v: store.__setitem__("s", v)))
        try:
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "big.mp4")
                with open(p, "wb") as f:
                    f.seek(300 * 2**20 - 1)
                    f.write(b"\0")
                sent = run(hub.jobs.deliver(2, p, "big.mp4"))
        finally:
            mtproto.install(None, None)
        self.assertEqual(len(sent), 1)                           # one file, not 7 parts of 50MB
        self.assertEqual(fake.sent[0][1], 300 * 2**20)
        self.assertEqual(fake.started, "1:T")
        self.assertEqual(store["s"], "SESSION-STRING")           # one sign-in, kept
        self.assertEqual(sent[0]["message_id"], 77)

    def test_range_reader_aligns(self):
        class C:
            async def iter_download(self, media, offset=0, limit=None, chunk_size=0, request_size=0):
                self.args = (offset, limit)
                data = bytes(range(256)) * 8192          # 2MB
                pos = offset
                n = 0
                while pos < len(data) and (limit is None or n < limit):
                    yield data[pos:pos + chunk_size]
                    pos += chunk_size
                    n += 1

        async def go(c):
            return b"".join([b async for b in mtproto.iter_range(c, None, 600000, 600009)])
        c = C()
        out = run(go(c))
        self.assertEqual(len(out), 10)
        self.assertEqual(c.args[0] % 4096, 0)
        self.assertEqual(out, (bytes(range(256)) * 8192)[600000:600010])


# ---------------------------------------------------------------------------------------------- the storage group
class VaultTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.tg = self.hub.tg
        self.threads = iter(range(100, 200))
        orig = self.tg.call

        async def call(method, **p):
            await orig(method, **p)
            if method == "createForumTopic":
                return {"message_thread_id": next(self.threads)}
            if method in ("sendMessage", "copyMessage"):
                return {"message_id": next(self.threads) + 1000}
            return True
        self.tg.call = call
        import app.vault as V
        V.SEND_GAP = 0

    def test_offer_setup_topics_and_control(self):
        v = self.hub.vault
        upd = {"chat": {"id": -100555, "type": "supergroup", "is_forum": True, "title": "מחסן"}, "from": {"id": 1},
               "new_chat_member": {"status": "administrator", "can_manage_topics": True, "can_delete_messages": True,
                                   "can_pin_messages": True}}
        self.assertTrue(run(v.on_my_chat_member(upd)))
        self.assertIn("זו קבוצת המחסן", self.tg.sent[-1][1])
        info = run(v.setup(-100555, "מחסן"))
        self.assertEqual(len(info["topics"]), 8)
        self.assertTrue(v.ready())
        names = [p["name"] for m, p in self.tg.calls if m == "createForumTopic"]
        self.assertIn("📣 הודעות ועדכונים", names)
        self.assertTrue(any(m == "pinChatMessage" for m, p in self.tg.calls))
        run(v.setup(-100555, "מחסן"))                            # again: no new topics
        self.assertEqual(len([1 for m, p in self.tg.calls if m == "createForumTopic"]), 8)

    def test_news_in_announcements_and_edited_in_place(self):
        v = self.hub.vault
        run(v.setup(-100555, "מחסן"))
        news = v.topic("news")
        run(v.news("סריקה 10%", key="scan"))
        run(v.news("סריקה 50%", key="scan"))
        sends = [p for m, p in self.tg.calls if m == "sendMessage" and p.get("chat_id") == -100555]
        self.assertTrue(all(p["message_thread_id"] == news for p in sends))
        self.assertTrue(any(m == "editMessageText" and p.get("text") == "סריקה 50%" for m, p in self.tg.calls))

    def test_routing(self):
        self.assertEqual(route("video", "Movie.2010.1080p.mkv"), "movies")
        self.assertEqual(route("video", "Show.S02E05.mkv"), "series")
        self.assertEqual(route("audio", "song.mp3"), "music")
        self.assertEqual(route("document", "Movie.he.srt"), "subs")
        self.assertEqual(route("document", "app-1.2.apk"), "apk")
        self.assertEqual(route("backup", "hub-backup.db.gz.enc"), "backups")

    def test_link_cache_sends_from_the_group(self):
        v = self.hub.vault
        run(v.setup(-100555, "מחסן"))
        v.remember("yt:abc:v720", -100555, 4242, "video", "clip.mp4", 10)
        name = run(self.hub.jobs.from_cache(2, "yt:abc:v720"))
        self.assertEqual(name, "clip.mp4")
        self.assertIn(("copyMessage", {"chat_id": 2, "from_chat_id": -100555, "message_id": 4242}), self.tg.calls)

    def test_backup_is_encrypted(self):
        blob = encrypt_backup("secret-1", b"SQLite format 3\0data")
        self.assertNotIn(b"SQLite", blob)
        self.assertEqual(decrypt_backup("secret-1", blob), b"SQLite format 3\0data")
        with self.assertRaises(ValueError):
            decrypt_backup("other", blob)

    def test_refresh_admin_only_and_single(self):
        from app import vault_refresh
        v = self.hub.vault
        run(v.setup(-100555, "מחסן"))
        run(v.on_callback(2, -100555, "vt:refresh", "c1"))
        self.assertIn(("answerCallbackQuery", {"callback_query_id": "c1", "text": "רק מנהלי הבוט יכולים ללחוץ כאן.",
                                               "show_alert": False}), self.tg.calls)

        async def slow_run_all(**kw):
            await asyncio.sleep(0.2)
            return {}
        self.hub.movies.run_all = slow_run_all

        async def go():
            await v.on_callback(1, -100555, "vt:refresh", "c2")
            await asyncio.sleep(0.01)
            await v.on_callback(1, -100555, "vt:refresh", "c3")              # while it runs
            await vault_refresh._state["task"]
        run(go())
        answers = {p["callback_query_id"]: p.get("text", "") for m, p in self.tg.calls if m == "answerCallbackQuery"}
        self.assertIn("מתחיל", answers["c2"])
        self.assertIn("כבר רץ", answers["c3"])
        edits = [p for m, p in self.tg.calls if m == "editMessageText" and p.get("chat_id") == -100555]
        self.assertTrue(any("הרענון הסתיים" in p["text"] for p in edits))           # the same pinned message
        self.assertFalse(vault_refresh.running())


# ---------------------------------------------------------------------------------------------- the governor
class GovernorTests(unittest.TestCase):
    def test_pace_drops_on_flood_and_long_wait_halts(self):
        notes = []
        t = [1000.0]

        async def notify(text):
            notes.append(text)

        async def sleep(s):
            t[0] += s
        g = Governor(notify=notify, now=lambda: t[0], sleep=sleep)

        async def go():
            r0 = g.rate
            await g.on_flood(10, "GetHistory")
            self.assertLess(g.rate, r0)
            await g.acquire()                                   # waits the pause out (fake clock)
            self.assertGreaterEqual(t[0], 1010)
            await g.on_flood(400, "GetHistory")
            with self.assertRaises(GovernorHalted):
                await g.acquire()
            await asyncio.sleep(0)
        run(go())
        self.assertTrue(notes and "נעצרו" in notes[0])

    def test_wrap_gates_every_request(self):
        class FloodWaitError(Exception):
            def __init__(self, s):
                self.seconds = s

        class C:
            def __init__(self):
                self.n = 0

            async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
                self.n += 1
                if self.n == 1:
                    raise FloodWaitError(1)
                return "ok"
        g = Governor(sleep=lambda s: asyncio.sleep(0))
        c = C()
        g.wrap(c)

        async def go():
            return await c._call(None, object())
        self.assertEqual(run(go()), "ok")                        # a short wait: waited out and sent again
        self.assertEqual(g.floods, 1)
        self.assertEqual(c.flood_sleep_threshold, 0)


# ---------------------------------------------------------------------------------------------- restricted content
class RestrictTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db
        self.r = self.hub.restrict
        self.r.see_user({"id": 777, "username": "yy15yy26"})
        self.normal = add_movie(self.db, "רגיל", gid=35)
        self.adult = add_movie(self.db, "ארוטי", rflags=ADULT)
        self.kr = add_movie(self.db, "Korean drama", gid=18, rflags=ASIA, region="kr")
        self.minor = add_movie(self.db, "bad", rflags=MINOR | ADULT)
        self.hub.movies._home_hit = None

    def ids(self, uid):
        with as_viewer(uid):
            return {c["id"] for c in self.hub.movies.browse(limit=60)["items"]}

    def test_owner_bound_by_numeric_id(self):
        self.assertTrue(self.r.is_owner(777))
        self.assertFalse(self.r.see_user({"id": 999, "username": "yy15yy26"}))   # a username taken later: no
        self.assertFalse(self.r.is_owner(999))

    def test_who_sees_what(self):
        self.assertEqual(self.ids(2), {self.normal})                     # user
        self.assertEqual(self.ids(1), {self.normal})                     # the main admin too
        self.assertEqual(self.ids(777), {self.normal, self.adult, self.kr})   # the owner (never the minors one)
        self.r.set_adult_allowed(777, [2])
        self.assertEqual(self.ids(2), {self.normal, self.adult})         # allowed by name: 18+, not Asian
        with self.assertRaises(PermissionError):
            self.r.set_adult_allowed(1, [5])                             # the main admin cannot

    def test_every_path(self):
        mv = self.hub.movies
        for uid in (2, 1):
            with as_viewer(uid):
                self.assertIsNone(mv.item(self.adult))
                self.assertIsNone(mv.item(self.kr))
                self.assertFalse(any(r["id"] == self.adult for r in mv.search("ארוטי")))
                self.assertNotIn(ADULT_GENRE, [g["id"] for g in mv.genre_counts()])
                h = mv.home()
                seen = {c["id"] for row in h["rows"] for c in row["items"]} | {c["id"] for c in h["hero"]}
                self.assertFalse(seen & {self.adult, self.kr, self.minor})
                self.assertEqual(mv.stats()["titles"], 1)
        with as_viewer(777):
            self.assertIsNotNone(mv.item(self.adult))
            self.assertIsNone(mv.item(self.minor))
        src = self.db.one("SELECT id FROM movie_sources WHERE movie_id=?", (self.adult,))["id"]
        from app.movies import MovieError
        with self.assertRaises(MovieError):
            run(mv.send(src, 2))                                          # sending checks the receiver

    def test_flags_from_text(self):
        self.assertEqual(text_flags("Some.Movie.2020.1080p"), 0)
        self.assertEqual(text_flags("סרט ארוטי"), ADULT)
        self.assertTrue(text_flags("erotic", "teen") & MINOR)
        self.assertEqual(region_of("ko"), "kr")
        self.assertEqual(region_of("he", ["IL"]), "")                    # Israel is not "Asia" here
        self.assertEqual(region_of("en", ["JP"]), "jp")

    def test_genre_visibility(self):
        self.r.set_genre(777, 35, ["user", "main"])
        self.assertNotIn(self.normal, self.ids(2))                     # hidden from users
        self.assertNotIn(self.normal, self.ids(1))                     # and from the main admin (id 1)
        self.assertIn(self.normal, self.ids(777))
        with as_viewer(2):
            self.assertNotIn(35, [g["id"] for g in self.hub.movies.genre_counts()])
            self.assertEqual(self.hub.movies.browse(genre=35)["items"], [])
        self.r.set_titles_too(777, False)
        self.assertIn(self.normal, self.ids(2))                        # only the genre itself
        with self.assertRaises(PermissionError):
            self.r.set_genre(1, 35, [])

    def test_bot_inline_and_screen(self):
        bot = Bot(self.hub)
        upd = {"update_id": 5, "message": {"message_id": 5, "chat": {"id": 777, "type": "private"},
                                           "from": {"id": 777, "username": "yy15yy26"}, "text": "/genres"}}
        self.hub.s.allowed_ids.add(777)
        run(bot.handle(upd))
        self.assertTrue(any("ז'אנרים גלויים" in t for _c, t, _k in self.hub.tg.sent))
        upd["message"]["from"] = {"id": 2}
        upd["message"]["chat"]["id"] = 2
        n = len(self.hub.tg.sent)
        run(bot.handle(upd))
        self.assertFalse(any("ז'אנרים גלויים" in t for _c, t, _k in self.hub.tg.sent[n:]))


class FastTests(unittest.TestCase):
    def test_slow_button_is_answered_early(self):
        from app.fast import FastAck
        calls = []

        class T:
            async def call(self, method, **p):
                calls.append((method, p))

            async def send_message(self, chat, text, **kw):
                calls.append(("msg", text))
        fa = FastAck(T())

        async def go():
            task = fa.begin_callback("q1", 5)
            await asyncio.sleep(0.5)
            handled, _ = await fa.intercept({"callback_query_id": "q1", "text": "נשלח", "show_alert": True})
            fa.end_callback("q1", task)
            return handled
        self.assertTrue(run(go()))
        self.assertEqual(calls[0], ("answerCallbackQuery", {"callback_query_id": "q1"}))
        self.assertIn(("msg", "ℹ️ נשלח"), calls)

    def test_fast_button_is_answered_once(self):
        from app.fast import FastAck

        class T:
            async def call(self, method, **p):
                raise AssertionError("no early answer for a fast button")
        fa = FastAck(T())

        async def go():
            task = fa.begin_callback("q2", 5)
            handled, _ = await fa.intercept({"callback_query_id": "q2"})
            fa.end_callback("q2", task)
            await asyncio.sleep(0.4)
            return handled
        self.assertFalse(run(go()))


class RunningTests(unittest.TestCase):
    def test_card_lists_running_and_queued(self):
        from app.running import frame, snapshot
        hub = make_hub()
        j = Job(1, "scan", 1, "-1001")
        j.status, j.detail = "running", "נקראו 50/200 קבצים"
        hub.jobs.items[1] = j
        k = Job(2, "download", 2, "https://x")
        hub.jobs.items[2] = k
        s = snapshot(hub)
        self.assertEqual([i["id"] for i in s["running"]], [1])
        self.assertEqual(s["running"][0]["progress"], 0.25)
        self.assertEqual([i["id"] for i in s["queued"]], [2])
        fr = frame(hub)
        self.assertIn("25%", fr.text)
        self.assertIn("ממתינות", fr.text)
        json.dumps(s)


if __name__ == "__main__":
    unittest.main()
