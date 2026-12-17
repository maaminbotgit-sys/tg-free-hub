"""2.33.0: watching and subtitles - the signed stream with Range, the format check, MX / VLC, "▶️ צפייה" in the bot,
"🚩 / ✏️" (an admin's name survives rebuilds), subtitles (Wizdom, OpenSubtitles free, groups, 💬, by version), lyrics in
downloaded songs, subtitles in downloaded videos (never burned in)."""
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import dl_extras, features, newdefaults, stream, subs  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.restrict import ADULT  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HAS_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def run(c):
    return asyncio.run(c)


def add_title(db, title, kind="movie", episodes=(), rflags=0, chat=-1001):
    db.x("INSERT INTO movies(key,type,title,title_en,added,n_sources,rflags) VALUES(?,?,?,?,?,1,?)",
         (f"{kind}:{title}", kind, title, title, time.time(), rflags))
    mid = db.one("SELECT id FROM movies WHERE key=?", (f"{kind}:{title}",))["id"]
    sids = []
    for i, (s, e) in enumerate(episodes or [(0, 0)]):
        sids.append(db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,name,size,season,episode,ts) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?)", (mid, f"g:{chat}:{mid * 100 + i}", "grp", chat, mid * 100 + i,
                                                         f"{title}.2010.1080p.WEB-DL.x264-GRP.mkv", 10_000, s, e, time.time())))
    return mid, sids


class Resp:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._b, self.content = status, body, content

    def json(self):
        return self._b


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    async def get(self, url, **kw):
        self.calls.append(("GET", url))
        for k, v in self.routes.items():
            if k in url:
                return v() if callable(v) else v
        return Resp(404, {})

    async def post(self, url, **kw):
        self.calls.append(("POST", url))
        for k, v in self.routes.items():
            if k in url:
                return v() if callable(v) else v
        return Resp(404, {})


# ---------------------------------------------------------------------------------------------- the stream
class StreamTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.hub.s.public_url = "https://hub.example"
        self.st = self.hub.streamer

    def test_token_signed_short_lived_and_checked(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        tok = self.st.token(2, sid)
        self.assertEqual(self.st.read(tok), (sid, 2))
        bad = tok[:-1] + ("0" if tok[-1] != "0" else "1")
        with self.assertRaises(stream.StreamError):
            self.st.read(bad)                                         # tampered
        with self.assertRaises(stream.StreamError):
            self.st.read(self.st.token(2, sid, ttl=-5))               # expired
        other = self.st.token(2, sid).replace(f"{sid}.2.", f"{sid}.3.")
        with self.assertRaises(stream.StreamError):
            self.st.read(other)                                       # another user's link
        self.assertTrue(self.st.url(2, sid).startswith("https://hub.example/api/stream/"))

    def test_restricted_title_never_streams(self):
        mid, (sid,) = add_title(self.hub.db, "Adult thing", rflags=ADULT)
        self.hub.restrict.changed()
        for uid in (1, 2):                                            # main admin and user: never (20.5 / 20.6)
            with self.assertRaises(stream.StreamError):
                self.st.read(self.st.token(uid, sid))

    def test_range_parsing(self):
        p = self.st.parse_range
        self.assertEqual(p("bytes=0-", 1000), (0, 999))
        self.assertEqual(p("bytes=100-199", 1000), (100, 199))
        self.assertEqual(p("bytes=900-5000", 1000), (900, 999))
        self.assertEqual(p("bytes=-100", 1000), (900, 999))
        self.assertIsNone(p("bytes=2000-", 1000))
        self.assertIsNone(p(None, 1000))
        self.assertIsNone(p("items=1-2", 1000))

    def test_intents_mx_and_vlc(self):
        it = self.st.intents("https://hub.example/api/stream/abc", "סרט: שם", "https://hub.example/api/subs/file/x.srt")
        self.assertIn("package=com.mxtech.videoplayer.ad", it["mx"])
        self.assertIn("package=com.mxtech.videoplayer.pro", it["mx_pro"])
        self.assertIn("package=org.videolan.vlc", it["vlc"])
        self.assertIn("S.subtitles_location=https%3A%2F%2Fhub.example", it["vlc"])
        self.assertTrue(it["mx"].startswith("intent://hub.example/api/stream/abc#Intent;scheme=https;type=video/*;"))
        self.assertTrue(all(v.endswith("end") for v in it.values()))

    def test_per_user_limit(self):
        self.st.begin(2)
        self.st.begin(2)
        with self.assertRaises(stream.StreamError):
            self.st.begin(2)
        self.st.end(2)
        self.st.begin(2)
        for _ in range(5):
            self.st.begin(1)                                          # admins: no limit

    def test_mime(self):
        self.assertEqual(self.st.mime("a.mkv"), "video/x-matroska")
        self.assertEqual(self.st.mime("a.mp4"), "video/mp4")
        self.assertEqual(self.st.mime("noext"), "video/mp4")


@unittest.skipUnless(HAS_FF, "ffmpeg is needed")
class ProbeTests(unittest.TestCase):
    def make(self, acodec, vcodec="libx264", ext="mkv"):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "t." + ext)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64:r=10", "-f", "lavfi",
                        "-i", "sine=d=1", "-c:v", vcodec, "-c:a", acodec, "-shortest", out], check=True)
        data = Path(out).read_bytes()
        shutil.rmtree(d)
        return data

    def test_ac3_is_known_ahead(self):
        info = run(stream.probe_bytes(self.make("ac3")[:2 * 2**20], "x.mkv"))
        self.assertEqual(info["video"], "h264")
        self.assertFalse(info["browser_ok"])
        self.assertEqual(info["why"], ["ac3"])

    def test_aac_plays(self):
        info = run(stream.probe_bytes(self.make("aac"), "x.mkv"))
        self.assertTrue(info["browser_ok"])
        self.assertEqual(info["audio"][0]["codec"], "aac")

    def test_garbage_is_unknown_not_a_crash(self):
        info = run(stream.probe_bytes(b"not a video at all", "x.mkv"))
        self.assertFalse(info["known"])
        self.assertFalse(info["browser_ok"])


class StreamWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fastapi_stub.install()
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            raise unittest.SkipTest("real FastAPI installed: covered by the app itself")

    def setUp(self):
        from app.main import create_app
        from tests.test_core_api import ADMIN, USER, call
        self.call, self.admin, self.user = call, ADMIN, USER
        self.hub = make_hub()
        self.hub.s.public_url = "https://hub.example"
        self.app = create_app(self.hub.s)
        self.app.state.hub = self.hub

    def req(self, method, url, user=None, body=None, headers=None):
        return self.call(self.app, method, url, user=user or self.user, body=body, headers=headers)

    def fake_source(self, data: bytes):
        async def locate(sid):
            return object(), SimpleNamespace(media=data), len(data), "Movie.mkv"

        async def iter_range(c, media, start, end, chunk=512 * 1024):
            yield media[start:end + 1]
        self.hub.streamer.locate = locate
        return mock.patch("app.media.mtproto.iter_range", iter_range)

    def body(self, res):
        async def read():
            return b"".join([x async for x in res.body])
        return run(read())

    def test_watch_returns_signed_url_intents_and_episodes(self):
        mid, sids = add_title(self.hub.db, "Show", "series", [(1, 1), (1, 2), (2, 1)])
        st, res = self.req("POST", "/api/movies/watch", body={"source_id": sids[1]})
        self.assertEqual(st, 200)
        self.assertTrue(res["url"].startswith("https://hub.example/api/stream/"))
        self.assertEqual((res["prev"], res["next"]), (sids[0], sids[2]))
        self.assertIn("mx", res["intents"])
        self.assertEqual(res["mime"], "video/x-matroska")
        self.assertIn("עונה 1 פרק 2", res["title"])

    def test_watch_hidden_for_restricted(self):
        mid, (sid,) = add_title(self.hub.db, "Adult thing", rflags=ADULT)
        self.hub.restrict.changed()
        for u in (self.user, self.admin):
            st, _ = self.req("POST", "/api/movies/watch", user=u, body={"source_id": sid})
            self.assertEqual(st, 404)

    def test_stream_range_206(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        data = bytes(range(256)) * 40
        tok = self.hub.streamer.token(2, sid)
        with self.fake_source(data):
            st, res = self.req("GET", f"/api/stream/{tok}", headers={"range": "bytes=100-299"})
            self.assertEqual(st, 206)
            self.assertEqual(res.headers["Content-Range"], f"bytes 100-299/{len(data)}")
            self.assertEqual(res.headers["Accept-Ranges"], "bytes")
            self.assertEqual(self.body(res), data[100:300])
            st, res = self.req("GET", f"/api/stream/{tok}")
            self.assertEqual(st, 200)
            self.assertEqual(self.body(res), data)
            st, res = self.req("HEAD", f"/api/stream/{tok}", headers={"range": "bytes=0-9"})
            self.assertEqual((st, res.headers["Content-Length"]), (206, "10"))
        self.assertEqual(self.hub.streamer.active.get(2, 0), 0)          # the limit is given back after each stream

    def test_stream_bad_token_and_switch(self):
        st, res = self.req("GET", "/api/stream/1.2.3.abc")
        self.assertEqual(st, 404)
        self.assertTrue(re.search("[א-ת]", res["detail"]))
        self.hub.core.reg.set_state("stream_api", "off", 1)
        st, _ = self.req("POST", "/api/movies/watch", body={"source_id": 1})
        self.assertEqual(st, 404)

    def test_rename_admin_now_user_to_review(self):
        mid, _ = add_title(self.hub.db, "Wrong Name")
        st, res = self.req("POST", f"/api/movies/{mid}/rename", user=self.admin, body={"title": "הכותר הנכון"})
        self.assertEqual((st, res["applied"]), (200, True))
        self.assertEqual(self.hub.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "הכותר הנכון")
        st, res = self.req("POST", f"/api/movies/{mid}/rename", body={"title": "שם אחר"})
        self.assertEqual((st, res["applied"]), (200, False))
        q = self.hub.acc.pending("movie")
        self.assertEqual([(x["kind"], x["guess"]) for x in q], [("rename", "שם אחר")])
        st, res = self.req("DELETE", f"/api/movies/{mid}/rename", user=self.admin)
        self.assertEqual((st, res["title"]), (200, "Wrong Name"))
        st, _ = self.req("DELETE", f"/api/movies/{mid}/rename")       # a user can't undo
        self.assertEqual(st, 400)

    def test_subs_routes(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        self.hub.subs.search = mock.AsyncMock(return_value=[{"id": "w1", "version": "x", "source": "wizdom", "score": 0.5}])
        st, res = self.req("GET", f"/api/subs/{sid}?lang=he")
        self.assertEqual((st, len(res["items"])), (200, 1))
        self.hub.subs.fetch = mock.AsyncMock(return_value=("a.srt", "1\n00:00:01,000 --> 00:00:02,000\nשלום\n"))
        st, res = self.req("POST", f"/api/subs/{sid}/fetch", body={"id": "w1"})
        self.assertEqual(st, 200)
        self.assertTrue(res["vtt"].startswith("WEBVTT"))
        self.assertIn("00:00:01.000", res["vtt"])
        h = res["srt_url"].rsplit("/", 1)[1]
        st, f = self.req("GET", f"/api/subs/file/{h}")
        self.assertEqual(st, 200)
        self.assertIn("שלום", f.body.decode())
        st, _ = self.req("PUT", "/api/me/subs-lang", body={"lang": "en"})
        self.assertEqual(self.hub.db.meta_get("subs_lang:2", ""), "en")


class RenameCatalogTests(unittest.TestCase):
    def test_manual_title_survives_tmdb_and_approval_applies(self):
        hub = make_hub()
        mid, _ = add_title(hub.db, "Old")
        hub.streamer.rename(1, mid, "שם ידני")
        hub.movies._apply_tmdb(mid, {"title": "TMDB Title", "title_en": "TMDB Title", "year": 2010, "overview": "", "poster": "",
                                     "backdrop": "", "rating": 7.0, "votes": 10, "tmdb_id": 5, "genre_ids": [], "type": "movie"})
        self.assertEqual(hub.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "שם ידני")
        mid2, _ = add_title(hub.db, "Other")
        hub.streamer.rename(2, mid2, "הצעה")
        rid = hub.db.one("SELECT id FROM review_queue WHERE kind='rename'")["id"]
        run(hub.acc.apply(rid, 1, True))
        self.assertEqual(hub.db.one("SELECT title FROM movies WHERE id=?", (mid2,))["title"], "הצעה")
        self.assertTrue(hub.streamer.manual(mid2))
        self.assertFalse(hub.db.q("SELECT 1 FROM review_learned"))       # a rename teaches no filter rule


# ---------------------------------------------------------------------------------------------- subtitles
def zip_of(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return b.getvalue()


SRT = "1\n00:00:01,000 --> 00:00:02,500\nשלום עולם\n\n2\n00:00:03,000 --> 00:00:04,000\nשורה שנייה\n"


class SubsTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.s = self.hub.subs

    def test_version_score_prefers_the_same_release(self):
        f = "Inception.2010.1080p.WEB-DL.x264-GRP.mkv"
        good = subs.version_score(f, "Inception.2010.1080p.WEB-DL.x264-GRP")
        mid = subs.version_score(f, "Inception.2010.1080p.BluRay.x264-OTHER")
        bad = subs.version_score(f, "Inception.2010.DVDRip.XviD")
        self.assertGreater(good, mid)
        self.assertGreater(mid, bad)

    def test_text_tools(self):
        self.assertEqual(subs.to_text("שלום".encode("cp1255")), "שלום")
        self.assertEqual(subs.to_text("שלום".encode("utf-8")), "שלום")
        files = subs.unpack(zip_of({"a/Inception.srt": SRT, "readme.txt": "x", "__MACOSX/a.srt": "y"}))
        self.assertEqual([n for n, _ in files], ["Inception.srt"])
        self.assertEqual(subs.unpack(b"plain", "x.srt"), [("x.srt", b"plain")])
        self.assertTrue(subs.srt_to_vtt(SRT).startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500"))
        ass = "[Script Info]\n[Events]\nDialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\i1}שלום\\Nעולם\n"
        self.assertEqual(subs.ass_to_srt(ass).strip(), "1\n00:00:01,000 --> 00:00:02,500\nשלום\nעולם")

    def test_wizdom_then_cache_in_vault(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        self.hub.db.x("UPDATE movies SET imdb_id='tt1375666' WHERE id=?", (mid,))
        http = FakeHttp({"wizdom.xyz/api/releases/tt1375666": Resp(200, {"subs": [
            {"id": 11, "version": "Inception.2010.DVDRip.XviD"}, {"id": 12, "version": "Inception.2010.1080p.WEB-DL.x264-GRP"}]}),
            "wizdom.xyz/api/files/sub/12": Resp(200, None, zip_of({"Inception.WEB-DL.srt": SRT}))})
        self.s._http = http
        put = []

        async def put_bytes(name, data, caption="", topic=None):
            put.append((name, topic))
            return {"chat": {"id": -100}, "message_id": 5, "document": {"file_id": "F1"}}
        self.hub.vault.ready = lambda: True
        self.hub.vault.topic = lambda name: 7
        self.hub.vault.put_bytes = put_bytes
        items = run(self.s.search(sid, "he"))
        self.assertEqual([x["id"] for x in items][:2], ["w12", "w11"])     # the same version first
        name, text = run(self.s.fetch(sid, "w12"))
        self.assertIn("שלום עולם", text)
        self.assertEqual(put, [("Inception.WEB-DL.srt", "subs")])           # kept in 💬
        again = run(self.s.search(sid, "he"))
        self.assertTrue(again[0]["cached"])                                   # next time: from the storage group
        self.hub.tg.download = mock.AsyncMock(return_value=SRT.encode())
        name2, text2 = run(self.s.fetch(sid, again[0]["id"]))
        self.assertIn("שורה שנייה", text2)

    def test_series_episode_from_wizdom(self):
        mid, sids = add_title(self.hub.db, "Show", "series", [(2, 3)])
        self.hub.db.x("UPDATE movies SET imdb_id='tt1' WHERE id=?", (mid,))
        self.s._http = FakeHttp({"releases/tt1": Resp(200, {"subs": {"2": {"3": [{"id": 9, "version": "S02E03"}]}}})})
        self.assertEqual([x["id"] for x in run(self.s.search(sids[0], "he"))], ["w9"])

    def test_opensubtitles_free_only_and_quota_message(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        self.assertEqual(run(self.s.opensubtitles("tt1", "en")), [])          # no free key set: not asked at all
        reg = self.hub.core.reg
        reg.set_cfg("subs_opensubtitles", {"api_key": "K"}, 1) if hasattr(reg, "set_cfg") else None
        with mock.patch.object(features, "cfg", lambda k, f, d=None: "K" if f == "api_key" else (d if d is not None else "")):
            self.s._http = FakeHttp({"/subtitles?": Resp(200, {"data": [{"attributes": {"release": "Inception.WEB",
                                                                                               "files": [{"file_id": 77}]}}]}),
                                            "/download": Resp(406, {"message": "quota", "remaining": -1})})
            got = run(self.s.opensubtitles("tt1375666", "en"))
            self.assertEqual(got, [{"id": "o77", "version": "Inception.WEB", "source": "opensubtitles"}])
            with self.assertRaises(subs.SubsError) as e:
                run(self.s.fetch(sid, "o77", "en"))
            self.assertIn("מכסה", str(e.exception))
        src = (ROOT / "app/subs.py").read_text(encoding="utf-8")
        self.assertNotIn("vip-api", src)                                       # free use only (1.3 / 19)

    def test_groups_ask_hebrew_then_original_and_collect(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        self.s.set_sub_group(-500, True)
        sent, replies = [], {}

        class Msg:
            def __init__(self, id, reply=None, name=""):
                self.id, self.reply_to_msg_id = id, reply
                self.file = SimpleNamespace(name=name) if name else None

        class Client:
            async def send_message(self, ent, text):
                sent.append(text)
                return Msg(100 + len(sent))

            def iter_messages(self, ent, min_id=0, limit=80):
                async def gen():
                    for m in replies.get(len(sent), []):
                        yield m
                return gen()

            async def download_media(self, m, file=bytes):
                return zip_of({"Inception.heb.srt": SRT})

        replies[2] = [Msg(200, reply=102, name="Inception.zip"), Msg(201, reply=55, name="other.srt")]
        tgu = self.hub.tguser
        tgu.configured = lambda: True
        tgu.client = mock.AsyncMock(return_value=Client())
        tgu.peer = mock.AsyncMock(return_value="ENT")

        async def nosleep(_):
            return None
        got = run(self.s.from_groups(["אינספשן", "Inception", "Inception"], sleep=nosleep, collect_for=0))
        self.assertEqual(sent, ["#תרגום אינספשן", "#תרגום Inception"])          # Hebrew first, then the original (no repeat)
        self.assertEqual([n for n, _ in got], ["Inception.heb.srt"])             # only answers to our own messages
        self.s.set_sub_group(-500, False)
        self.assertEqual(run(self.s.from_groups(["x"], sleep=nosleep)), [])

    def test_ask_later_once(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        calls = []

        async def ask(source_id, lang="he"):
            calls.append(source_id)
            return 0
        self.s.ask_groups = ask

        async def go():
            a = self.s.ask_later(sid)
            b = self.s.ask_later(sid)
            await asyncio.sleep(0.01)
            c = self.s.ask_later(sid)                       # done, and asked less than 6 hours ago
            d = self.s.ask_later(sid, asked_by_user=True)   # a user's request: after 10 minutes only
            return a, b, c, d
        self.assertEqual(run(go()), (True, True, False, False))
        self.assertEqual(calls, [sid])


# ---------------------------------------------------------------------------------------------- downloads: lyrics, subtitles
class DlExtrasTests(unittest.TestCase):
    def test_helpers(self):
        self.assertEqual(dl_extras.guess_song("Adele - Hello (Official Video).m4a", {}), ("Hello", "Adele"))
        self.assertEqual(dl_extras.guess_song("x.m4a", {"title": "T", "artist": "A"}), ("T", "A"))
        self.assertEqual(dl_extras.lrc_text([{"t": 62.5, "text": "שלום"}, {"t": 5, "text": "a"}]),
                         "[01:02.50]שלום\n[00:05.00]a")

    def test_subtitles_are_never_burned(self):
        a = dl_extras.embed_subs_args("v.mp4", "s.srt", "o.mp4", "he")
        self.assertIn("mov_text", a)
        self.assertEqual(a[a.index("-c") + 1], "copy")                          # the picture is copied
        self.assertNotIn("-vf", a)
        self.assertNotIn("-filter_complex", a)
        self.assertEqual(a[a.index("-disposition:s:0") + 1], "0")              # off until the viewer turns it on
        self.assertIn("language=heb", a)
        self.assertEqual(dl_extras.embed_subs_args("v.mkv", "s.srt", "o.mkv", "en")[dl_extras.embed_subs_args(
            "v.mkv", "s.srt", "o.mkv", "en").index("-c:s") + 1], "srt")
        for f in ("app/dl_extras.py", "app/stream.py", "app/subs.py", "web/core/player.js"):
            txt = (ROOT / f).read_text(encoding="utf-8")
            self.assertNotRegex(txt, r"subtitles=|\bass=|burn_in|-vf\"?,\s*\"subtitles")

    @unittest.skipUnless(HAS_FF, "ffmpeg is needed")
    def test_lyrics_written_into_a_song(self):
        hub = make_hub()
        ex = hub.dl_extras
        d = tempfile.mkdtemp()
        try:
            song = os.path.join(d, "Adele - Hello.m4a")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac", song], check=True)
            got = {"status": "synced", "lines": [{"t": 1.0, "text": "Hello, it's me"}], "plain": "Hello, it's me"}
            job = SimpleNamespace(user_id=2, detail="", note="")
            with mock.patch("app.music.lyrics.fetch", mock.AsyncMock(return_value=got)):
                path, side = run(ex.finish(job, song, d, audio=True))
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", path],
                                 capture_output=True, text=True).stdout
            self.assertIn("Hello, it's me", out)
            self.assertEqual(side, [])                                           # lrc_file is off by default
            self.assertIn("Poweramp", job.note)                                  # Telegram's player shows no lyrics
            hub.core.reg.set_state("lrc_file", "on", 1)
            with mock.patch("app.music.lyrics.fetch", mock.AsyncMock(return_value=got)):
                path, side = run(ex.finish(SimpleNamespace(user_id=2, detail="", note=""), path, d, audio=True))
            self.assertEqual([os.path.basename(x) for x in side], ["Adele - Hello.lrc"])
            self.assertIn("[00:01.00]Hello", Path(side[0]).read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(d)

    @unittest.skipUnless(HAS_FF, "ffmpeg is needed")
    def test_embedded_track_keeps_mp4(self):
        d = tempfile.mkdtemp()
        try:
            v = os.path.join(d, "v.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=2:s=64x64:r=10", "-c:v", "libx264", v],
                           check=True)
            srt = os.path.join(d, "s.srt")
            Path(srt).write_text(SRT, encoding="utf-8")
            o = os.path.join(d, "o.mp4")
            subprocess.run(dl_extras.embed_subs_args(v, srt, o, "he"), check=True)
            info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", o],
                                             capture_output=True, text=True).stdout)
            kinds = {s["codec_type"]: s for s in info["streams"]}
            self.assertEqual(kinds["subtitle"]["codec_name"], "mov_text")
            # (MP4 always marks its first subtitle track as enabled; it is still a track the player switches, not burned in)
            self.assertEqual(kinds["video"]["codec_name"], "h264")
        finally:
            shutil.rmtree(d)

    def test_video_subs_file_sidecar(self):
        hub = make_hub()
        d = tempfile.mkdtemp()
        try:
            v = os.path.join(d, "clip.mp4")
            Path(v).write_bytes(b"x")

            async def fake_run(cmd, timeout=0):
                os.makedirs(os.path.join(d, "subs"), exist_ok=True)
                Path(d, "subs", "s.he.srt").write_text(SRT, encoding="utf-8")
                return "", ""
            job = SimpleNamespace(user_id=2, detail="", note="")
            with mock.patch.object(dl_extras, "run", fake_run), mock.patch("app.media.net.ytdlp_base", lambda: ["yt-dlp"]):
                path, side = run(hub.dl_extras.finish(job, v, d, subs={"lang": "he", "mode": "file"}, url="https://x.y/v"))
            self.assertEqual(path, v)
            self.assertEqual([os.path.basename(x) for x in side], ["clip.he.srt"])
        finally:
            shutil.rmtree(d)

    def test_extras_never_cost_the_file(self):
        hub = make_hub()
        job = SimpleNamespace(user_id=2, detail="", note="")
        with mock.patch.object(hub.dl_extras, "_song", mock.AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(run(hub.dl_extras.finish(job, "/tmp/a.mp3", "/tmp", audio=True)), ("/tmp/a.mp3", []))


# ---------------------------------------------------------------------------------------------- the link flow, the bot
class LinkSubsTests(unittest.TestCase):
    def test_languages_order_hebrew_first(self):
        from app.linkflow import LinkFlow
        self.assertEqual(LinkFlow.sub_langs({"subs": ["fr", "en", "he"], "auto_subs": ["ar", "en"]}), ["he", "en", "ar", "fr"])


class BotTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.hub.s.public_url = "https://hub.example"
        self.bot = Bot(self.hub)

    def last(self):
        return self.hub.tg.sent[-1][2]

    def test_watch_button_after_send(self):
        mid, (sid,) = add_title(self.hub.db, "Inception")
        run(self.bot.mv_extra.after_send(2, 2, sid))
        kb = self.last()["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["web_app"]["url"], f"https://hub.example/movies.html#play={sid}")
        n = len(self.hub.tg.sent)
        self.hub.core.reg.set_state("watch_button", "off", 1)
        run(self.bot.mv_extra.after_send(2, 2, sid))
        self.assertEqual(len(self.hub.tg.sent), n)                        # nothing else to offer for a movie

    def test_rename_from_the_bot(self):
        mid, _ = add_title(self.hub.db, "Wrong")
        self.assertIn("לא תואם", self.bot.mv_extra.rename_row(2, {"id": mid})[0][0]["text"])
        self.assertIn("שינוי שם", self.bot.mv_extra.rename_row(1, {"id": mid})[0][0]["text"])
        run(self.bot.mv_extra.on_callback(1, 1, f"mvr:{mid}", "cb"))
        self.assertEqual(self.bot.pending[1], f"mv_rename:{mid}")
        run(self.bot.pending_action(1, 1, f"mv_rename:{mid}", "נכון"))
        self.assertEqual(self.hub.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "נכון")
        run(self.bot.mv_extra.on_callback(1, 1, f"mvr:{mid}:undo", "cb"))
        self.assertEqual(self.hub.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "Wrong")
        run(self.bot.pending_action(2, 2, f"mv_rename:{mid}", "הצעה"))
        self.assertEqual(self.hub.db.one("SELECT guess FROM review_queue WHERE kind='rename'")["guess"], "הצעה")

    def test_subs_groups_and_language_commands(self):
        self.hub.db.x("INSERT INTO tg_groups(chat_id,title) VALUES(-77,'תרגומים')")
        run(self.bot.command(1, 1, "/subsgroups"))
        kb = self.last()["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["callback_data"], "sbg:-77")
        run(self.bot.on_callback({"id": "c", "from": {"id": 1}, "data": "sbg:-77", "message": {"chat": {"id": 1}, "message_id": 9}}))
        self.assertEqual(self.hub.subs.sub_groups(), [-77])
        run(self.bot.command(2, 2, "/subslang en"))
        self.assertEqual(self.hub.db.meta_get("subs_lang:2", ""), "en")
        run(self.bot.command(2, 2, "/subsgroups add -5"))                   # users: no
        self.assertEqual(self.hub.subs.sub_groups(), [-77])


class SwitchTests(unittest.TestCase):
    def test_registered_and_on_by_default(self):
        hub = make_hub()
        reg = hub.core.reg
        for k in newdefaults.V233_NEW:
            self.assertTrue(reg.has(k), k)
            self.assertIn(k, features.LIVE)
            self.assertIn(k, features.DEFAULT_ON)
        self.assertNotIn("lrc_file", features.DEFAULT_ON)
        self.assertIn(("defaults:2.33.0", newdefaults.V233_NEW), newdefaults.STEPS)

    def test_player_script_is_loaded_and_valid(self):
        page = (ROOT / "web/movies.html").read_text(encoding="utf-8")
        self.assertIn('src="core/player.js"', page)
        self.assertIn("play=", page)
        js = (ROOT / "web/core/player.js").read_text(encoding="utf-8")
        for word in ("parseCues", "renameButton", "/api/movies/watch", "/api/subs/", "mxtech" if False else "intents"):
            self.assertIn(word, js)
        if shutil.which("node"):
            r = subprocess.run(["node", "-e", "new Function(require('fs').readFileSync(process.argv[1],'utf8'))",
                                str(ROOT / "web/core/player.js")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
