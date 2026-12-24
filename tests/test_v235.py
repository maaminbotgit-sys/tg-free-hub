"""2.35.0: which movie is this picture or video from (caption, OCR, the AI, TMDB; no faces), the catalog's files with the
name inside each file, and the full player of the Android app (Media3 ExoPlayer + FFmpeg)."""
import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features, identify, newdefaults  # noqa: E402
from app.apk import native  # noqa: E402
from app.restrict import ADULT  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from tests.test_v234 import TG, add_title  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OWNER = 777


def run(c):
    return asyncio.run(c)


class FakeTMDB:
    def __init__(self, results):
        self.results, self.calls = results, []

    async def get(self, path, **kw):
        self.calls.append((path, kw))
        if path == "/search/multi":
            return {"results": self.results(kw["query"]) if callable(self.results) else self.results}
        if path.endswith("/credits"):
            return {"cast": [{"name": "Leonardo DiCaprio"}, {"name": "Elliot Page"}]}
        return {}


INCEPTION = {"media_type": "movie", "id": 27205, "title": "התחלה", "original_title": "Inception", "release_date": "2010-07-15",
             "overview": "גנב שגונב סודות מתוך חלומות.", "poster_path": "/i.jpg", "genre_ids": [28, 878], "vote_average": 8.4,
             "popularity": 90}


def hub():
    h = make_hub()
    h.tg = TG()
    h.s.admin_ids = {1, OWNER}
    h.s.public_url = "https://hub.example"
    h.restrict.see_user({"id": OWNER, "username": "yy15yy26"})
    return h


class IdentifyTests(unittest.TestCase):
    def setUp(self):
        self.hub = hub()
        self.idm = self.hub.ident
        self.tm = FakeTMDB([INCEPTION, {"media_type": "movie", "id": 1, "title": "Other", "original_title": "Other film",
                                        "release_date": "2001-01-01", "popularity": 3}])
        self.hub.movies.tmdb = lambda: self.tm

    def msg(self, **kw):
        m = {"message_id": 9, "chat": {"id": 2, "type": "private"}, "from": {"id": 2}}
        m.update(kw)
        return m

    def test_asks_first_only_for_pictures_and_short_videos(self):
        self.assertTrue(run(self.idm.offer(2, 2, self.msg(photo=[{"file_id": "P1"}]))))
        q = self.hub.tg.sent[-1]
        self.assertEqual(q[1], "🔎 לבדוק איזה סרט זה?")
        self.assertTrue(q[2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].startswith("idm:y:"))
        self.assertTrue(self.idm.wants(self.msg(video={"file_id": "V", "duration": 120}), 2))
        self.assertFalse(self.idm.wants(self.msg(video={"file_id": "V", "duration": 7200}), 2))     # a whole movie: the library
        self.assertFalse(self.idm.wants(self.msg(video={"file_id": "V", "duration": 60}), 1))       # an admin's upload
        self.assertFalse(self.idm.wants(self.msg(photo=[{"file_id": "P"}], caption="/poster"), 2))
        self.assertFalse(self.idm.wants(self.msg(video={"file_id": "V", "duration": 60}, caption="⟦gm:-1:2⟧"), 2))
        self.hub.core.reg.set_state("identify_media", "off", 1)
        self.assertFalse(self.idm.wants(self.msg(photo=[{"file_id": "P"}]), 2))

    def test_caption_first_then_sure_post_then_catalog_search(self):
        run(self.idm.offer(2, 2, self.msg(photo=[{"file_id": "P1"}], caption="Inception 2010 1080p")))
        tok = self.hub.tg.sent[-1][2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
        with mock.patch.object(identify, "ocr_lines", side_effect=AssertionError("no OCR when the caption names it")):
            run(self.idm.on_callback(2, 2, f"idm:y:{tok}", "c"))
        post = self.hub.tg.of("sendPhoto")[-1]
        self.assertIn("<b>התחלה</b> (2010)", post["caption"])
        self.assertIn("Inception", post["caption"])
        self.assertIn("Leonardo DiCaprio", post["caption"])
        self.assertIn("אקשן", post["caption"])
        self.assertIn("לחפש במאגר?", post["caption"])
        search = post["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertEqual(search, f"idm:s:{tok}:m27205")
        mid, sids = add_title(self.hub.db, "Inception", tmdb_id=27205)
        self.hub.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text) VALUES(-1001,?,1,'d','🎬 התחלה | 2010 | מדובב')", (mid * 100,))
        self.hub.db.x("INSERT INTO src_meta(source_id,title,at) VALUES(?,?,?)", (sids[0], "Inception.2010.BluRay", time.time()))
        run(self.idm.on_callback(2, 2, search, "c"))
        text, kw = self.hub.tg.sent[-1][1], self.hub.tg.sent[-1][2]
        for part in ("Inception (2010)", "Inception.S0E0.mkv", "🎬 התחלה | 2010 | מדובב", "בתוך הקובץ: Inception.2010.BluRay", "1080p"):
            self.assertIn(part, text)
        row = kw["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(row[0]["callback_data"], f"mvs:{sids[0]}")
        self.assertEqual(row[1]["web_app"]["url"], f"https://hub.example/movies.html#play={sids[0]}")

    def test_unsure_shows_maybe_and_not_found_offers_request(self):
        self.tm.results = [{**INCEPTION, "title": "Incepción", "original_title": "Incepcion"},
                           {"media_type": "tv", "id": 5, "name": "Inception Show", "original_name": "Inception Show", "popularity": 80}]
        run(self.idm.offer(2, 2, self.msg(photo=[{"file_id": "P1"}], caption="inceptoin")))
        tok = self.hub.tg.sent[-1][2]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
        run(self.idm.on_callback(2, 2, f"idm:y:{tok}", "c"))
        self.assertEqual(self.hub.tg.sent[-1][1], "🤔 אולי אחד מאלה:")
        run(self.idm.on_callback(2, 2, f"idm:p:{tok}:1", "c"))
        post = self.hub.tg.sent[-1] if not self.hub.tg.of("sendPhoto") else None
        cap = post[1] if post else self.hub.tg.of("sendPhoto")[-1]["caption"]
        self.assertIn("Inception Show", cap)
        run(self.idm.on_callback(2, 2, f"idm:s:{tok}:s5", "c"))
        self.assertIn("עוד לא במאגר", self.hub.tg.sent[-1][1])

    def test_ocr_then_ai_order(self):
        _fastapi_stub.install()
        import app.movies.search_web  # noqa: F401 - (so it can be patched)
        calls = []
        self.idm.picture = mock.AsyncMock(return_value=b"img")
        with mock.patch.object(identify, "ocr_lines", lambda d: calls.append("ocr") or ["INCEPTION"]):
            names, how = run(self.idm.guesses({"kind": "photo", "file_id": "P", "caption": "", "name": ""}))
        self.assertEqual((names, how), (["INCEPTION"], "ocr"))
        with mock.patch.object(identify, "ocr_lines", lambda d: []), \
                mock.patch("app.movies.search_web.poster_title", mock.AsyncMock(return_value="Inception")):
            names, how = run(self.idm.guesses({"kind": "photo", "file_id": "P", "caption": "", "name": ""}))
        self.assertEqual((names, how), (["Inception"], "ai"))

    def test_no_adult_and_asian_only_for_owner(self):
        self.tm.results = [{**INCEPTION, "adult": True}, {**INCEPTION, "id": 9, "original_language": "ko", "title": "Korean"}]
        self.assertEqual(run(self.idm.candidates(["Inception"], 2)), [])
        self.assertEqual([c["title"] for c in run(self.idm.candidates(["Inception"], OWNER))], ["Korean"])
        mid, sids = add_title(self.hub.db, "Adult", rflags=ADULT, tmdb_id=27205)
        self.hub.restrict.changed()
        for uid in (1, 2):
            self.assertEqual(self.idm.results(uid, "movie", 27205, "Adult"), [])

    def test_no_faces(self):
        src = (ROOT / "app/identify.py").read_text(encoding="utf-8").lower()
        for word in ("face_recognition", "facenet", "insightface", "haarcascade", "deepface"):
            self.assertNotIn(word, src)

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract is needed")
    def test_real_ocr(self):
        from PIL import Image, ImageDraw, ImageFont
        im = Image.new("RGB", (900, 260), "white")
        d = ImageDraw.Draw(im)
        d.text((40, 70), "INCEPTION", fill="black", font=ImageFont.load_default(size=110))
        import io
        b = io.BytesIO()
        im.save(b, "JPEG")
        self.assertIn("INCEPTION", " ".join(identify.ocr_lines(b.getvalue())).upper())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is needed")
    def test_title_inside_a_file(self):
        d = tempfile.mkdtemp()
        try:
            out = os.path.join(d, "t.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=64x64", "-metadata", "title=Inception.2010.BluRay",
                            "-c:v", "libx264", out], check=True)
            self.assertEqual(run(identify.meta_title(Path(out).read_bytes())), "Inception.2010.BluRay")
        finally:
            shutil.rmtree(d)


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fastapi_stub.install()
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            raise unittest.SkipTest("real FastAPI installed: covered by the app itself")

    def test_identify_route(self):
        from app.main import create_app
        from tests.test_core_api import USER, call
        h = hub()
        app = create_app(h.s)
        app.state.hub = h
        h.ident.from_picture = mock.AsyncMock(return_value={"best": {"title": "התחלה"}, "maybe": [], "how": "ocr", "results": []})
        img = "data:image/jpeg;base64," + base64.b64encode(b"x").decode()
        st, r = call(app, "POST", "/api/movies/identify", user=USER, body={"image": img})
        self.assertEqual((st, r["best"]["title"]), (200, "התחלה"))
        h.ident.from_picture = mock.AsyncMock(return_value={"best": None, "maybe": [], "how": "", "results": []})
        st, r = call(app, "POST", "/api/movies/identify", user=USER, body={"image": img})
        self.assertEqual(st, 404)
        self.assertIn("לא זיהיתי", r["detail"])


class NativePlayerTests(unittest.TestCase):
    def test_apply_native_adds_the_full_player(self):
        src = native.APPLY_NATIVE
        compile(src, "apply_native.py", "exec")
        self.assertIn("media3-ffmpeg-decoder:1.9.0+1", src)
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "tools"))
            Path(d, "tools", "apply_native.py").write_text(src, encoding="utf-8")
            Path(d, "app.json").write_text(json.dumps({"package": "com.x.movies", "native": ["apk_native_player"]}), encoding="utf-8")
            main = os.path.join(d, "android", "app", "src", "main")
            os.makedirs(main)
            Path(main, "AndroidManifest.xml").write_text('<manifest>\n<application>\n<activity android:name=".MainActivity">\n'
                                                         '</activity>\n</application>\n</manifest>', encoding="utf-8")
            Path(d, "android", "app", "build.gradle").write_text("dependencies {\n    implementation 'x'\n}\n", encoding="utf-8")
            r = subprocess.run([sys.executable, os.path.join(d, "tools", "apply_native.py")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            g = Path(d, "android", "app", "build.gradle").read_text()
            self.assertIn('implementation "androidx.media3:media3-exoplayer:1.9.0"', g)
            self.assertIn("org.jellyfin.media3:media3-ffmpeg-decoder", g)
            m = Path(main, "AndroidManifest.xml").read_text()
            self.assertIn('android:name=".HubPlayerActivity"', m)
            self.assertIn('android:supportsPictureInPicture="true"', m)
            java = os.path.join(main, "java", "com", "x", "movies")
            self.assertIn("registerPlugin(HubPlayerPlugin.class);", Path(java, "MainActivity.java").read_text())
            act = Path(java, "HubPlayerActivity.java").read_text()
            for part in ("EXTENSION_RENDERER_MODE_ON", "hardwareAccelerated", "setSubtitleConfigurations", "enterPictureInPictureMode",
                         "setPreferredAudioLanguages", "package com.x.movies;"):
                self.assertIn(part, act)
            self.assertIn('@CapacitorPlugin(name = "HubPlayer")', Path(java, "HubPlayerPlugin.java").read_text())
            r = subprocess.run([sys.executable, os.path.join(d, "tools", "apply_native.py")], capture_output=True, text=True)
            self.assertEqual(Path(d, "android", "app", "build.gradle").read_text().count("media3-exoplayer"), 1)   # idempotent
        finally:
            shutil.rmtree(d)

    def test_switch_reaches_the_build_and_the_page(self):
        from app.apk_x import NATIVE
        self.assertIn("apk_native_player", NATIVE)
        js = (ROOT / "web/core/player.js").read_text(encoding="utf-8")
        self.assertIn("HubPlayer", js)
        self.assertIn("apk_native_player", js)


class SwitchTests(unittest.TestCase):
    def test_registered_on_by_default(self):
        h = make_hub()
        for k in newdefaults.V235_NEW:
            self.assertTrue(h.core.reg.has(k), k)
            self.assertIn(k, features.LIVE)
            self.assertIn(k, features.DEFAULT_ON)

    def test_versions_and_docs(self):
        from app.version import APP_VERSION
        cl = (ROOT / "CHANGELOG_HE.md").read_text(encoding="utf-8")
        for v in ("2.31.0", "2.32.0", "2.33.0", "2.34.0", "2.35.0"):
            self.assertIn(f"## {v}", cl)
        self.assertGreaterEqual(tuple(map(int, APP_VERSION.split("."))), (2, 35, 0))
        if (ROOT / "Dockerfile").exists():          # an update from the bot installs no Dockerfile (server only)
            self.assertIn("tesseract-ocr-heb", (ROOT / "Dockerfile").read_text())


if __name__ == "__main__":
    unittest.main()
