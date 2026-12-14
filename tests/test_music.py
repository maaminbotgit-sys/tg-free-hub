"""Music: matching, links, the self-building library (one copy per song), quotas, streaming helpers, app sign-in,
download preferences and repeated link downloads."""
import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest

from tests import _httpx_stub

_httpx_stub.install()

from app import applogin, prefs  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.media import net  # noqa: E402
from app.media.common import MediaError  # noqa: E402
from app.music import links, match, youtube  # noqa: E402
from app.music.service import MusicError  # noqa: E402
from app.music.stream import parse_range, sliced, disposition  # noqa: E402
from app.security import read_token  # noqa: E402
from tests.test_core import FakeClient  # noqa: E402


def run(c):
    return asyncio.run(c)


class Resp:
    def __init__(self, data=None, status=200, content=b"", text=""):
        self.status_code = status
        self._data = data
        self.content = content
        self.text = text
        self.headers = {}

    def json(self):
        return self._data


DZ_TRACK = {"id": 3135556, "title": "Blinding Lights", "duration": 200, "readable": True,
            "artist": {"id": 4050205, "name": "The Weeknd"},
            "album": {"id": 1, "title": "After Hours", "cover_big": "https://img/x.jpg", "cover_medium": "https://img/m.jpg"},
            "type": "track"}


class FakeHTTP:
    """Deezer API + covers + Spotify embed, offline."""
    def __init__(self):
        self.calls = []
        self.spotify_html = ""

    async def get(self, url, params=None, timeout=None, headers=None, follow_redirects=None):
        self.calls.append(url)
        if url.endswith("/track/3135556"):
            return Resp(DZ_TRACK)
        if url.endswith("/search"):
            q = (params or {}).get("q", "")
            if "nothing" in q:
                return Resp({"data": []})
            return Resp({"data": [DZ_TRACK]})
        if "/chart/" in url:
            return Resp({"tracks": {"data": [DZ_TRACK]}, "albums": {"data": []}, "artists": {"data": []},
                         "playlists": {"data": [{"id": 9, "title": "Hits", "picture_big": "", "nb_tracks": 50}]}})
        if url.endswith("/genre"):
            return Resp({"data": [{"id": 0, "name": "All"}, {"id": 132, "name": "Pop", "picture_big": ""}]})
        if url.endswith("/search/playlist"):
            return Resp({"data": [{"id": 77, "title": "Top Israel", "nb_tracks": 50, "user": {"name": "Deezer Charts"}}]})
        if "/playlist/5" in url:
            return Resp({"id": 5, "title": "My list", "picture_big": "https://img/p.jpg",
                         "tracks": {"data": [DZ_TRACK, {**DZ_TRACK, "id": 42, "title": "Save Your Tears", "duration": 215}]}})
        if "open.spotify.com/embed" in url:
            return Resp(status=200, text=self.spotify_html)
        if url.startswith("https://img/"):
            return Resp(status=200, content=b"\xff\xd8jpeg")
        return Resp({"error": {"code": 800}})


class FakeTG:
    def __init__(self):
        self.sent, self.calls, self.audio = [], [], []
        self.client = None

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return {"message_id": len(self.sent)}

    async def call(self, method, **p):
        self.calls.append((method, p))
        if method == "getMe":
            return {"id": 999, "username": "hub_bot"}
        if method == "getChatMember":
            return {"status": "administrator", "can_post_messages": True}
        return {}

    async def send_audio_path(self, chat_id, path, **kw):
        self.audio.append((chat_id, os.path.basename(path), kw))
        n = len(self.audio)
        return {"message_id": 500 + n, "chat": {"id": chat_id},
                "audio": {"file_id": f"FILE{n}", "file_unique_id": f"U{n}", "file_size": 4_000_000, "mime_type": "audio/mp4"}}

    async def file_url(self, file_id):
        return f"https://api.telegram.org/file/botX/{file_id}.m4a", 4_000_000


def make(**kw):
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2, 3}, secret_key="k" * 20, **kw)
    db = DB(":memory:")
    tg = FakeTG()
    hub = Hub(s, db, tg, AIRouter(db, "k", FakeClient([]), 5))
    http = FakeHTTP()
    hub.music._http = http
    hub.music.dz._http = http
    return hub, tg, http


class YT:
    """Stands in for yt-dlp: search results and a downloaded file."""
    def __init__(self):
        self.searches, self.downloads = [], []
        self.results = [{"id": "AAAAAAAAAAA", "title": "The Weeknd - Blinding Lights (Live)", "channel": "x", "duration": 210},
                        {"id": "BBBBBBBBBBB", "title": "Blinding Lights", "channel": "The Weeknd - Topic", "duration": 201}]
        self.fail = ""

    def install(self, test):
        orig = (youtube.search, youtube.download_audio, youtube.tag)

        async def search(q, n=8):
            self.searches.append(q)
            return list(self.results)

        async def download_audio(yt_id, dest, max_mb=60):
            if self.fail:
                raise MediaError(self.fail)
            self.downloads.append(yt_id)
            p = os.path.join(dest, yt_id + ".m4a")
            with open(p, "wb") as f:
                f.write(b"\x00" * 1000)
            return p

        async def tag(src, out, meta, cover, fmt="m4a", bitrate=192):
            shutil.copy(src, out)
            return out
        youtube.search, youtube.download_audio, youtube.tag = search, download_audio, tag
        test.addCleanup(lambda: setattr(youtube, "search", orig[0]) or setattr(youtube, "download_audio", orig[1])
                        or setattr(youtube, "tag", orig[2]))


async def settle(hub):
    for _ in range(50):
        if not hub.music._fetching:
            return
        await asyncio.sleep(0.01)


class MatchTests(unittest.TestCase):
    def test_picks_official_audio_by_length(self):
        want = {"title": "Blinding Lights", "artist": "The Weeknd", "duration": 200}
        cands = [{"title": "The Weeknd - Blinding Lights (Official Video)", "channel": "TheWeekndVEVO", "duration": 263},
                 {"title": "Blinding Lights (Cover)", "channel": "Someone", "duration": 199},
                 {"title": "Blinding Lights", "channel": "The Weeknd - Topic", "duration": 201}]
        best, _ = match.pick(want, cands)
        self.assertEqual(best["channel"], "The Weeknd - Topic")

    def test_rejects_live_and_wrong_length(self):
        want = {"title": "תודה", "artist": "עומר אדם", "duration": 214}
        best, _ = match.pick(want, [{"title": "עומר אדם - תודה (לייב בקיסריה)", "channel": "x", "duration": 220},
                                    {"title": "עומר אדם - תודה", "channel": "x", "duration": 400}])
        self.assertIsNone(best)

    def test_same_song_key_ignores_feat_and_niqqud(self):
        self.assertEqual(match.key("Ed Sheeran feat. X", "Shape of You (Remastered 2020)"), match.key("Ed Sheeran", "Shape Of You"))
        self.assertEqual(match.key("עומר אדם", "תּוֹדָה"), match.key("עומר אדם", "תודה"))
        self.assertTrue(match.same_song({"artist": "A", "title": "B", "duration": 200}, {"artist": "a", "title": "b", "duration": 203}))
        self.assertFalse(match.same_song({"artist": "A", "title": "B", "duration": 200}, {"artist": "a", "title": "b", "duration": 260}))


class LinkTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(links.parse("https://www.deezer.com/he/playlist/908622995")["kind"], "playlist")
        self.assertEqual(links.parse("https://deezer.com/track/3135556?x=1")["id"], "3135556")
        self.assertEqual(links.parse("https://open.spotify.com/intl-he/album/4yP0hdKOZPNshxUOjY0cZj?si=1")["kind"], "album")
        self.assertEqual(links.parse("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")["source"], "spotify")
        self.assertEqual(links.parse("https://deezer.page.link/abcDEF")["source"], "deezer_short")
        self.assertIsNone(links.parse("https://youtube.com/watch?v=1"))

    def test_spotify_embed_page(self):
        data = {"props": {"pageProps": {"state": {"data": {"entity": {
            "name": "Road trip", "coverArt": {"sources": [{"url": "https://i/s.jpg", "width": 64}, {"url": "https://i/b.jpg", "width": 640}]},
            "trackList": [{"title": "Blinding Lights", "subtitle": "The Weeknd", "duration": 200040},
                          {"title": "שיר", "subtitle": "עומר אדם, אחר", "duration": 214000}]}}}}}}
        html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'
        r = links.spotify_from_html(html, "playlist")
        self.assertEqual(r["title"], "Road trip")
        self.assertEqual(r["cover"], "https://i/b.jpg")
        self.assertEqual(r["tracks"][0], {"title": "Blinding Lights", "artist": "The Weeknd", "duration": 200})
        self.assertEqual(r["tracks"][1]["artist"], "עומר אדם, אחר")
        with self.assertRaises(links.LinkError):
            links.spotify_from_html("<html>nothing</html>", "playlist")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg, self.http = make()
        self.m = self.hub.music
        self.yt = YT()
        self.yt.install(self)

    def test_needs_a_storage_channel_first(self):
        r = run(self.m.resolve(deezer_id=3135556))
        with self.assertRaises(MusicError) as cm:
            run(self.m.ensure(1, r["id"]))
        self.assertIn("ערוץ מחסן", str(cm.exception))
        with self.assertRaises(MusicError) as cm:
            run(self.m.ensure(2, r["id"]))
        self.assertIn("המנהל", str(cm.exception))

    def test_first_play_fetches_once_then_everybody_shares_it(self):
        self.m.set_store(-100123, "מחסן")

        async def go():
            r = await self.m.resolve(deezer_id=3135556)
            v = await self.m.ensure(2, r["id"])
            self.assertEqual(v["status"], "fetching")
            await settle(self.hub)
            v = self.m.view(self.m.row(r["id"]), 2)
            self.assertTrue(v["ready"], v)
            # the same song again, by name only (an import from Spotify): no second download, no second upload
            other = self.m.upsert_text({"title": "Blinding Lights", "artist": "The Weeknd", "duration": 201})
            self.assertEqual(other["id"], r["id"])                 # recognized as the same row
            t2 = self.m._insert({"title": "Blinding Lights (Remastered)", "artist": "The Weeknd feat. Nobody", "duration": 199,
                                 "deezer_id": 777})
            v2 = await self.m.ensure(3, t2)
            self.assertTrue(v2["ready"])                            # shared the stored file
            return r
        r = run(go())
        self.assertEqual(self.yt.downloads, ["BBBBBBBBBBB"])        # the Topic channel, by length
        self.assertEqual(len(self.tg.audio), 1)
        chat, name, kw = self.tg.audio[0]
        self.assertEqual(chat, -100123)
        self.assertEqual(kw["title"], "Blinding Lights")
        self.assertEqual(kw["performer"], "The Weeknd")
        self.assertEqual(self.m.used_today(2), 1)                   # only the real download counts
        self.assertEqual(self.m.used_today(3), 0)
        self.assertEqual(self.m.stats()["songs"], 1)
        self.assertTrue(self.m.row(r["id"])["file_id"])

    def test_no_match_on_youtube_is_explained(self):
        self.m.set_store(-100123, "מחסן")
        self.yt.results = [{"id": "CCCCCCCCCCC", "title": "Something else entirely", "channel": "x", "duration": 500}]
        r = run(self.m.resolve(deezer_id=3135556))
        run(self.m.ensure(1, r["id"]))
        run(settle(self.hub))
        row = self.m.row(r["id"])
        self.assertEqual(row["status"], "failed")
        self.assertIn("באורך הנכון", row["error"])
        self.assertEqual(self.yt.downloads, [])

    def test_youtube_block_is_explained(self):
        self.m.set_store(-100123, "מחסן")
        self.yt.fail = youtube.explain("ERROR: Sign in to confirm you're not a bot")
        r = run(self.m.resolve(deezer_id=3135556))
        run(self.m.ensure(1, r["id"]))
        run(settle(self.hub))
        self.assertIn("חוסם", self.m.row(r["id"])["error"])

    def test_quota_and_access_modes(self):
        self.m.set_store(-100123, "מחסן")
        self.hub.s.music_daily_quota = 1
        a = run(self.m.resolve(deezer_id=3135556))
        run(self.m.ensure(2, a["id"]))
        run(settle(self.hub))
        b = self.m._insert({"title": "Other", "artist": "X", "duration": 100, "deezer_id": 5})
        with self.assertRaises(MusicError) as cm:
            run(self.m.ensure(2, b))
        self.assertIn("מכסה", str(cm.exception))
        self.assertTrue(self.m.access(1)["youtube"] and self.m.access(1)["left"] is None)   # admins: no limit
        self.hub.s.music_youtube = "admins"
        with self.assertRaises(MusicError):
            run(self.m.ensure(3, b))
        self.hub.s.music_youtube = "off"
        self.assertFalse(self.m.access(1)["youtube"])
        self.assertTrue(run(self.m.ensure(3, a["id"]))["ready"])   # what is in the library always plays

    def test_likes_recent_and_import_from_deezer_and_spotify(self):
        r = run(self.m.resolve(deezer_id=3135556))
        self.assertTrue(self.m.toggle_like(2, r["id"]))
        self.assertEqual([t["id"] for t in self.m.likes(2)], [r["id"]])
        self.assertFalse(self.m.toggle_like(2, r["id"]))
        res = run(self.m.import_link(2, "https://www.deezer.com/en/playlist/5"))
        self.assertEqual(res["kind"], "playlist")
        self.assertEqual(len(res["playlist"]["tracks"]), 2)
        self.assertEqual(res["playlist"]["tracks"][0]["id"], r["id"])          # the same song row, not a copy
        run(self.m.import_link(2, "https://www.deezer.com/en/playlist/5"))     # again: refreshed, not doubled
        self.assertEqual(len(self.m.playlists(2)), 1)
        data = {"props": {"pageProps": {"state": {"data": {"entity": {"name": "Mix", "trackList": [
            {"title": "Blinding Lights", "subtitle": "The Weeknd", "duration": 200000},
            {"title": "nothing here", "subtitle": "Unknown", "duration": 100000}]}}}}}}
        self.http.spotify_html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
        res = run(self.m.import_link(3, "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"))
        self.assertEqual((res["matched"], res["total"]), (1, 2))
        self.assertEqual(res["playlist"]["tracks"][0]["id"], r["id"])
        self.m.played(2, r["id"])
        self.assertEqual(self.m.recents(2)[0]["id"], r["id"])
        with self.assertRaises(MusicError):
            run(self.m.import_link(2, "https://example.com/x"))

    def test_home_annotates_known_songs(self):
        r = run(self.m.resolve(deezer_id=3135556))
        h = run(self.m.home(2))
        self.assertTrue(h["catalog"])
        self.assertEqual(h["chart"][0]["id"], r["id"])
        self.assertEqual(h["israel"]["id"], 77)
        self.assertEqual([g["name"] for g in h["genres"]], ["Pop"])

    def test_signed_links(self):
        url = self.m.stream_url(7, 2)
        q = dict(x.split("=") for x in url.split("?")[1].split("&"))
        self.assertTrue(self.m.check_sig("s", 7, 2, int(q["e"]), q["t"]))
        self.assertFalse(self.m.check_sig("s", 8, 2, int(q["e"]), q["t"]))          # another song
        self.assertFalse(self.m.check_sig("s", 7, 9, int(q["e"]), q["t"]))          # another (unknown) user
        self.assertFalse(self.m.check_sig("s", 7, 2, int(time.time()) - 1, self.m.sig("s", 7, 2, int(time.time()) - 1)))
        d = self.m.download_url(7, 2, "mp3", 192)
        q = dict(x.split("=") for x in d.split("?")[1].split("&"))
        self.assertTrue(self.m.check_sig("d", 7, 2, int(q["e"]), q["t"], "mp3-192"))
        self.assertFalse(self.m.check_sig("d", 7, 2, int(q["e"]), q["t"], "mp3-320"))

    def test_storage_channel_offer_and_removal(self):
        bot = Bot(self.hub)
        upd = {"my_chat_member": {"chat": {"id": -100555, "type": "channel", "title": "המחסן"}, "from": {"id": 1},
                                  "new_chat_member": {"status": "administrator", "can_post_messages": True}}}
        run(bot.handle(upd))
        self.assertIn("הוא מחסן", self.tg.sent[-1][1])                       # movies or songs?
        datas = [b["callback_data"] for row in self.tg.sent[-1][2]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("sc:mv:-100555", datas)
        run(bot.handle({"callback_query": {"id": "c", "from": {"id": 1}, "data": "sc:mu:-100555",
                                            "message": {"chat": {"id": 1}, "message_id": 3}}}))
        self.assertEqual(self.m.store()["id"], -100555)
        self.assertIsNone(self.hub.movies.store())
        gone = {"my_chat_member": {**upd["my_chat_member"], "new_chat_member": {"status": "kicked"}}}
        run(bot.handle(gone))
        self.assertIsNone(self.m.store())
        # a regular user adding the bot to a channel does not get the offer
        n = len(self.tg.sent)
        run(bot.handle({"my_chat_member": {**upd["my_chat_member"], "from": {"id": 2}}}))
        self.assertEqual(len(self.tg.sent), n)


class StreamHelpers(unittest.TestCase):
    def test_parse_range(self):
        self.assertEqual(parse_range("bytes=0-", 1000), (0, 999))
        self.assertEqual(parse_range("bytes=100-199", 1000), (100, 199))
        self.assertEqual(parse_range("bytes=-100", 1000), (900, 999))
        self.assertEqual(parse_range("bytes=900-5000", 1000), (900, 999))
        self.assertIsNone(parse_range(None, 1000))
        with self.assertRaises(ValueError):
            parse_range("bytes=1000-", 1000)

    def test_sliced(self):
        async def chunks():
            for c in (b"abcd", b"efgh", b"ijkl"):
                yield c

        async def go(skip, n):
            return b"".join([c async for c in sliced(chunks(), skip, n)])
        self.assertEqual(run(go(2, 5)), b"cdefg")
        self.assertEqual(run(go(0, 12)), b"abcdefghijkl")
        self.assertEqual(run(go(9, 10)), b"jkl")

    def test_disposition_keeps_hebrew_names(self):
        d = disposition("עומר אדם - תודה.mp3")
        self.assertIn("filename*=UTF-8''", d)
        self.assertIn('filename="', d)

    def test_ffmpeg_args(self):
        a = youtube.ffmpeg_tag_args("in.m4a", "out.mp3", {"title": "ש", "artist": "א"}, "c.jpg", "mp3", 320)
        self.assertIn("320k", a)
        self.assertIn("attached_pic", a)
        b = youtube.ffmpeg_tag_args("in.m4a", "out.opus", {"title": "ש"}, "c.jpg", "opus")
        self.assertNotIn("1:v", b)                                   # Ogg/Opus: no picture stream
        c = youtube.ffmpeg_tag_args("in.m4a", "out.m4a", {}, None, "m4a")
        self.assertEqual(c[c.index("-c:a") + 1], "copy")             # stored as it is: no conversion


class PrefsTests(unittest.TestCase):
    def test_caps_and_defaults(self):
        hub, _, _ = make(dl_max_quality="480")
        self.assertEqual(prefs.get(hub, 2)["video"], "480")          # default 720 is above the limit
        self.assertEqual(prefs.get(hub, 1)["video"], "720")          # admins: no limit
        with self.assertRaises(ValueError):
            prefs.set_(hub, 2, video="1080")
        prefs.set_(hub, 2, audio="m4a", ask=True)
        p = prefs.get(hub, 2)
        self.assertEqual((p["audio"], p["ask"]), ("m4a", True))
        self.assertEqual(prefs.cap_quality(hub, 2, "best"), "480")
        self.assertEqual(prefs.cap_quality(hub, 1, "best"), "best")


class LinkDownloads(unittest.TestCase):
    def test_link_keys(self):
        a = net.link_key("https://youtube.com/shorts/XGtSJyjF8CA?si=abc")
        self.assertEqual(a, net.link_key("https://www.youtube.com/watch?v=XGtSJyjF8CA&feature=share"))
        self.assertEqual(a, net.link_key("https://youtu.be/XGtSJyjF8CA"))
        self.assertNotEqual(a, net.link_key("https://youtu.be/XGtSJyjF8CA", quality="1080"))
        self.assertNotEqual(net.link_key("https://youtu.be/XGtSJyjF8CA", True, fmt="mp3", bitrate=128),
                            net.link_key("https://youtu.be/XGtSJyjF8CA", True, fmt="mp3", bitrate=320))
        self.assertEqual(net.link_key("https://x.com/a?id=1&utm_source=t"), net.link_key("https://www.x.com/a/?id=1"))

    def test_same_link_is_sent_again_not_downloaded_again(self):
        from app.jobs import Jobs
        from tests.test_media import FakeTG2
        s = Settings(bot_token="1:T", admin_ids={1}, secret_key="k", download_admin_only=False, allowed_ids={2})
        db = DB(":memory:")
        tg = FakeTG2()
        hub = Hub(s, db, tg, AIRouter(db, "k", FakeClient([]), 5))
        hub.jobs = Jobs(hub)
        fetched = []

        async def fake_fetch(url, d, mb, audio=False, progress=lambda a, b: None, **kw):
            fetched.append(kw)
            p = os.path.join(d, "clip.mp4")
            open(p, "wb").write(b"0" * 3000)
            return p
        orig, orig_check = net.fetch, net.check_url
        net.fetch, net.check_url = fake_fetch, lambda u, allow_private=False: u
        try:
            async def go():
                j1 = hub.jobs.start_download(2, "https://youtube.com/shorts/XGtSJyjF8CA?si=1", quality="1080")
                await j1.task
                j2 = hub.jobs.start_download(2, "https://youtu.be/XGtSJyjF8CA")
                await j2.task
                return j1, j2
            j1, j2 = run(go())
        finally:
            net.fetch, net.check_url = orig, orig_check
        self.assertEqual(fetched[0]["quality"], "720")              # a regular user asked 1080: capped at 720
        self.assertEqual(len(fetched), 1)                           # the second time: no download
        self.assertEqual((j1.status, j2.status), ("done", "done"))
        self.assertTrue(any(c[0] == "sendDocument" and c[1].get("document") == "FID" for c in tg.calls))
        self.assertIn("כבר הורד", tg.sent[-1][1])


class AppLoginTests(unittest.TestCase):
    def test_login_through_the_bot(self):
        hub, tg, _ = make()
        bot = Bot(hub)
        code = applogin.new_code(hub.db)
        self.assertEqual(applogin.poll(hub.db, code, hub.s.secret_key, hub.is_allowed)["status"], "pending")
        run(bot.handle({"message": {"message_id": 1, "chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                                    "text": f"/start applogin_{code}"}}))
        self.assertIn("לאשר", tg.sent[-1][1])
        run(bot.handle({"callback_query": {"id": "c", "from": {"id": 2}, "data": f"al:ok:{code}",
                                            "message": {"chat": {"id": 2}, "message_id": 9}}}))
        r = applogin.poll(hub.db, code, hub.s.secret_key, hub.is_allowed)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(read_token(hub.s.secret_key, r["token"]), 2)
        with self.assertRaises(applogin.LoginError):                 # used once
            applogin.poll(hub.db, code, hub.s.secret_key, hub.is_allowed)

    def test_denied_and_expired(self):
        hub, tg, _ = make()
        code = applogin.new_code(hub.db)
        self.assertTrue(applogin.answer(hub.db, code, 2, False))
        self.assertEqual(applogin.poll(hub.db, code, hub.s.secret_key, hub.is_allowed)["status"], "denied")
        old = applogin.new_code(hub.db)
        hub.db.x("UPDATE app_logins SET created=? WHERE code=?", (time.time() - 700, old))
        self.assertFalse(applogin.answer(hub.db, old, 2, True))
        with self.assertRaises(applogin.LoginError):
            applogin.poll(hub.db, old, hub.s.secret_key, hub.is_allowed)


if __name__ == "__main__":
    unittest.main()


# ================================================================== 2.4.1: lyrics, filters, work files
from app import tmpclean  # noqa: E402
from app.music import lyrics as lyr  # noqa: E402

LRC = "[ar:someone]\n[00:01.50]שורה ראשונה\n[00:04.00][00:20.00]פזמון\n[00:07.25]\n[01:02.5]Last line\n"


class LyricsHTTP:
    def __init__(self, get_status=200, get_body=None, search=None):
        self.get_status, self.get_body, self.search = get_status, get_body, search or []
        self.calls = []

    async def get(self, url, params=None, headers=None, timeout=None, **kw):
        self.calls.append((url, dict(params or {})))
        if url.endswith("/get"):
            return Resp(self.get_body, status=self.get_status)
        return Resp(self.search)


class LyricsTests(unittest.TestCase):
    def test_parse_lrc(self):
        lines = lyr.parse_lrc(LRC)
        self.assertEqual([x["t"] for x in lines], [1.5, 4.0, 7.25, 20.0, 62.5])
        self.assertEqual(lines[1]["text"], "פזמון")
        self.assertEqual(lines[3]["text"], "פזמון")          # one line, two times
        self.assertEqual(lines[2]["text"], "")                # a pause between parts

    def test_exact_then_search_by_length(self):
        h = LyricsHTTP(200, {"syncedLyrics": LRC, "plainLyrics": "x"})
        got = run(lyr.fetch(h, "שיר", "אמן", "אלבום", 214))
        self.assertEqual(got["status"], "synced")
        self.assertEqual(h.calls[0][1]["duration"], 214)
        h = LyricsHTTP(404, None, [{"duration": 300, "syncedLyrics": LRC}, {"duration": 215, "plainLyrics": "מילים"},
                                   {"duration": 213, "syncedLyrics": LRC}])
        self.assertEqual(run(lyr.fetch(h, "שיר", "אמן", "", 214))["status"], "synced")   # synced, right length
        h = LyricsHTTP(404, None, [{"duration": 400, "syncedLyrics": LRC}])
        self.assertEqual(run(lyr.fetch(h, "שיר", "אמן", "", 214))["status"], "none")     # wrong version: nothing
        self.assertEqual(lyr.from_record({"instrumental": True})["status"], "instrumental")

    def test_kept_with_the_song(self):
        hub, tg, http = make()
        r = run(hub.music.resolve(deezer_id=3135556))
        h = LyricsHTTP(200, {"syncedLyrics": LRC})
        hub.music.lyrics._http = lambda: h
        a = run(hub.music.lyrics.get(r))
        b = run(hub.music.lyrics.get(r))
        self.assertEqual(a, b)
        self.assertEqual(len([c for c in h.calls if c[0].endswith("/get")]), 1)        # asked once
        hub.db.x("DELETE FROM music_lyrics")
        h2 = LyricsHTTP(404, None, [])
        hub.music.lyrics._http = lambda: h2
        self.assertEqual(run(hub.music.lyrics.get(r))["status"], "none")
        run(hub.music.lyrics.get(r))
        self.assertEqual(len(h2.calls), 2)                   # "none" is remembered too (asked again after a week)


class SongFilterTests(unittest.TestCase):
    def test_not_songs(self):
        for title, d in (("פודקאסט: עומר אדם מספר", 3000), ("הקלטה של השיעור", 200), ("Interview with The Weeknd", 300),
                         ("Lofi beats 3 hours", 900), ("anything", 0), ("Some song", 16 * 60)):
            self.assertFalse(match.is_song_like({"title": title, "duration": d}), title)
        self.assertTrue(match.is_song_like({"title": "עומר אדם - תודה", "duration": 214}))
        self.assertTrue(match.is_song_like({"title": "The Interview", "duration": 200}, "The Interview"))   # the song's name

    def test_a_podcast_with_the_right_length_is_not_taken(self):
        hub, tg, http = make()
        yt = YT()
        yt.install(self)
        yt.results = [{"id": "PPPPPPPPPPP", "title": "The Weeknd - Blinding Lights podcast episode 3", "channel": "The Weeknd - Topic",
                       "duration": 200}]
        hub.music.set_store(-1, "מחסן")
        r = run(hub.music.resolve(deezer_id=3135556))
        run(hub.music.ensure(1, r["id"]))
        run(settle(hub))
        self.assertEqual(hub.music.row(r["id"])["status"], "failed")
        self.assertEqual(yt.downloads, [])

    def test_storage_channel_is_never_read(self):
        hub, tg, http = make()
        bot = Bot(hub)
        post = lambda chat, mid: {"channel_post": {"message_id": mid, "chat": {"id": chat, "type": "channel"},
                                                   "audio": {"file_id": f"F{mid}", "file_unique_id": f"U{mid}", "file_size": 10,
                                                             "title": "הקלטה", "mime_type": "audio/ogg"}}}
        run(bot.handle(post(-500, 1)))                       # another channel the bot manages: indexed as before
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM files")["c"], 1)
        hub.music.set_store(-500, "מחסן")                    # becoming the storage: its posts leave the file library
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM files")["c"], 0)
        run(bot.handle(post(-500, 2)))
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM files")["c"], 0)


class WorkFilesTests(unittest.TestCase):
    def test_sweep_only_touches_its_own_folder(self):
        base = tempfile.mkdtemp()
        try:
            s = Settings(work_dir=base)
            keep = os.path.join(base, "user-file.txt")
            open(keep, "w").write("not ours")
            d = tmpclean.make_workdir(s, "music")
            open(os.path.join(d, "song.m4a"), "wb").write(b"0" * 2048)
            self.assertEqual(tmpclean.usage(s)[0], 1)
            self.assertEqual(tmpclean.sweep(s, 3600), (0, 0))          # fresh: kept (a download may be running)
            n, freed = tmpclean.sweep(s, 0)
            self.assertEqual((n, freed), (1, 2048))
            self.assertEqual(tmpclean.usage(s), (0, 0))
            self.assertTrue(os.path.exists(keep))                       # WORK_DIR's own files are never touched
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def test_music_fetch_leaves_nothing(self):
        base = tempfile.mkdtemp()
        try:
            hub, tg, http = make(work_dir=base)
            YT().install(self)
            hub.music.set_store(-1, "מחסן")
            r = run(hub.music.resolve(deezer_id=3135556))
            run(hub.music.ensure(1, r["id"]))
            run(settle(hub))
            self.assertTrue(hub.music.row(r["id"])["status"] == "ready")
            self.assertEqual(tmpclean.usage(hub.s), (0, 0))
            from app.syscheck import OK, SelfTest
            self.assertEqual(SelfTest(hub).temp_line()[0], OK)
        finally:
            shutil.rmtree(base, ignore_errors=True)
