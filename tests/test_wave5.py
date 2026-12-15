"""Wave 5 (2.12.0): music. Rows from plays, personal playlists, sharing, tags, bookmarks, follows, admin tools, switches."""
import asyncio
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.music.extras import clean_title, peaks_of, sort_key  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

W5 = sorted(features.LIVE & {
    "user_playlists", "radio_mode", "sleep_timer", "lyrics_search", "queue_manage", "crossfade", "equalizer", "top_charts_il",
    "download_album", "lyrics_translate", "song_share_link", "mood_playlists", "ai_playlist", "song_info_card", "failed_songs_log",
    "replace_song_file", "duplicate_songs", "music_quota_view", "karaoke_view", "daily_mix", "discover_weekly", "music_home_rows",
    "autoplay_similar", "song_resume_pos", "skip_silence", "volume_normalize", "cover_theme", "waveform_seek", "song_bookmarks",
    "song_in_playlists", "quick_add_playlist", "playlist_share", "collab_playlist", "playlist_sort", "playlist_drag_order",
    "playlist_stats", "playlist_search", "follow_artist", "artist_hebrew_sort", "song_tags", "listen_stats", "song_of_week",
    "song_link_time", "car_mode", "song_title_clean"})


def song(hub, title, artist="אמן", ready=True, dur=200):
    tid = hub.music._insert({"title": title, "artist": artist, "duration": dur})
    if ready:
        hub.db.x("UPDATE music_tracks SET status='ready', file_id='F', chat_id=1, message_id=?, ready_at=? WHERE id=?", (tid, time.time(), tid))
    return tid


class Wave5Tests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.x = self.hub.music.x
        self.hub.core.reg.set_many(W5, "on", 1, with_deps=True)

    def test_all_wave5_keys_are_built(self):
        self.assertEqual(len(W5), 45)
        for k in W5 + sorted(features.EXISTING_ON):
            self.assertEqual(self.hub.core.reg.get(k)["build_status"], "built", k)

    def test_existing_player_ideas_start_on_once(self):
        for k in features.EXISTING_ON:
            self.assertEqual(self.hub.core.reg.state(k), "on", k)
        self.hub.core.reg.set_state("repeat_shuffle", "off", 1, force=True)
        self.hub._seed_existing_on(self.hub.db)                    # a restart: the manager's choice is kept
        self.assertEqual(self.hub.core.reg.state("repeat_shuffle"), "off")

    def test_plays_make_rows_chart_and_stats(self):
        a, b = song(self.hub, "אחת"), song(self.hub, "שתיים", "אחר")
        for _ in range(3):
            self.x.record_play(5, a)
        self.x.record_play(6, b)
        self.assertEqual(self.x.chart()[0]["id"], a)
        self.assertEqual(self.x.most_played(5)[0]["id"], a)
        st = self.x.stats(5)
        self.assertEqual(st["plays"], 3)
        self.assertEqual(st["top_artist"], "אמן")
        self.assertEqual(self.x.home_rows(5), [])                  # a row needs at least 3 songs
        for t in (song(self.hub, "ג"), song(self.hub, "ד")):
            self.x.record_play(5, t)
        ids = [r["id"] for r in self.x.home_rows(5)]
        self.assertIn("most", ids)
        self.assertIn("chart", ids)

    def test_playlists_crud_order_sort_stats_and_owner(self):
        a, b, c = song(self.hub, "בית"), song(self.hub, "אלף", "ב"), song(self.hub, "גימל", "א", dur=60)
        pid = self.x.create(5, "  שלי  ")
        for t in (a, b, c):
            self.x.add(5, pid, t)
        self.assertEqual(self.x.add(5, pid, a), 0)                  # no duplicates
        self.assertEqual(self.x.last_playlist(5), pid)
        self.x.reorder(5, pid, [c, a])
        self.assertEqual([t["id"] for t in self.x.items(5, pid)["tracks"]], [c, a, b])
        self.assertEqual([t["title"] for t in self.x.items(5, pid, "name")["tracks"]], ["אלף", "בית", "גימל"])
        it = self.x.items(5, pid)
        self.assertEqual(it["stats"], {"count": 3, "minutes": round(460 / 60)})
        self.assertEqual(it["name"], "שלי")
        with self.assertRaises(ValueError):
            self.x.add(6, pid, a)                                   # someone else's list
        with self.assertRaises(ValueError):
            self.x.items(6, pid)
        self.assertEqual([p["id"] for p in self.x.containing(5, a)], [pid])

    def test_share_save_and_collab_join(self):
        a = song(self.hub, "שיר")
        pid = self.x.create(5, "ביחד")
        self.x.add(5, pid, a)
        tok = self.x.share(5, pid)
        self.assertEqual(self.x.share(5, pid), tok)                 # the same link every time
        copy = self.x.save_shared(6, tok)
        self.assertNotEqual(copy, pid)
        self.assertEqual(len(self.x.items(6, copy)["tracks"]), 1)
        self.assertEqual(self.x.join(7, tok), pid)
        b = song(self.hub, "עוד")
        self.x.add(7, pid, b)                                       # an editor now
        self.assertEqual(self.x.items(5, pid)["members"], 1)
        self.hub.core.reg.set_state("collab_playlist", "off", 1, force=True)
        with self.assertRaises(ValueError):
            self.x.add(7, pid, b)
        with self.assertRaises(ValueError):
            self.x.shared("nope")

    def test_tags_bookmarks_follow(self):
        a = song(self.hub, "שיר", "זמר")
        self.assertEqual(self.x.tag(5, a, " לריצה "), ["לריצה"])
        self.assertEqual([t["id"] for t in self.x.by_tag(5, "לריצה")], [a])
        self.assertEqual(self.x.tag(5, a, "לריצה", False), [])
        self.x.bookmark(5, a, 42, "פזמון")
        self.assertEqual(self.x.bookmarks(5, a)[0]["sec"], 42)
        self.assertTrue(self.x.follow(5, "זמר", True))
        self.assertTrue(self.x.follows(5, "זמר"))
        self.assertEqual(self.x.new_for_followers(), [])            # the first check only sets the clock
        b = song(self.hub, "חדש (Official Video)", "זמר")
        self.hub.db.x("UPDATE music_tracks SET ready_at=? WHERE id=?", (time.time() + 0.001, b))
        time.sleep(0.01)
        out = self.x.new_for_followers()
        self.assertEqual(out[0][0], 5)
        self.assertIn(f"sg_{b}", out[0][1])
        self.assertNotIn("Official", out[0][1])

    def test_names_clean_and_hebrew_sort(self):
        self.assertEqual(clean_title("שיר (Official Video)"), "שיר")
        self.assertEqual(clean_title("Song [Lyrics]"), "Song")
        self.assertEqual(sort_key("הַתִּקְוָה"), sort_key("התקוה"))
        self.assertEqual(sort_key('צ\'ק "בדיקה"'), sort_key("צק בדיקה"))
        self.hub.core.reg.set_state("song_title_clean", "off", 1, force=True)
        self.assertEqual(clean_title("שיר (Official Video)"), "שיר (Official Video)")

    def test_admin_duplicates_merge_and_failed_retry(self):
        a = song(self.hub, "Same Song", "X")
        b = self.hub.music._insert({"title": "Same Song", "artist": "X", "duration": 200})
        pid = self.x.create(5, "p")
        self.x.add(5, pid, b)
        self.x.tag(5, b, "t")
        dup = self.x.duplicates()
        self.assertEqual(len(dup), 1)
        self.assertEqual(self.x.merge(dup[0]["key"]), 1)
        self.assertEqual([t["id"] for t in self.x.items(5, pid)["tracks"]], [a])   # moved to the kept copy
        self.assertEqual(self.x.tags(5, a), ["t"])
        f = song(self.hub, "שבור", ready=False)
        self.hub.db.x("UPDATE music_tracks SET status='failed', error='x' WHERE id=?", (f,))
        self.assertEqual([r["id"] for r in self.x.failed()], [f])
        self.x.retry(f)
        self.assertEqual(self.x.failed(), [])

    def test_song_of_week(self):
        a = song(self.hub, "השבוע")
        self.assertIsNone(self.x.song_of_week())
        self.x.set_song_of_week(a)
        self.assertEqual(self.x.song_of_week()["id"], a)

    def test_peaks_from_samples(self):
        import array
        a = array.array("h", [0, 100, -200, 50] * 300 + [0] * 1200)
        pk = peaks_of(a.tobytes(), 10)
        self.assertEqual(len(pk), 10)
        self.assertEqual(max(pk), 100)
        self.assertEqual(pk[-1], 0)
        self.assertEqual(peaks_of(b"\x00\x01", 10), [])

    # ------------------------------------------------------------ HTTP
    def req(self, method, url, user=None, body=None):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        if not hasattr(self, "app"):
            self.app = create_app(self.hub.s)
            self.app.state.hub = self.hub
        return call(self.app, method, url, user=user or {"id": 5, "is_admin": False}, body=body)

    def test_http_me_playlists_and_switches(self):
        a = song(self.hub, "שיר")
        st, me = self.req("GET", "/api/music/me")
        self.assertEqual(st, 200)
        self.assertIn("run", me["moods"])
        self.assertIn("quota", me)
        st, r = self.req("POST", "/api/music/playlists", body={"name": "חדש"})
        self.assertEqual(st, 200)
        pid = r["id"]
        self.assertEqual(self.req("POST", f"/api/music/my/{pid}/add", body={"track_id": a})[0], 200)
        st, it = self.req("GET", f"/api/music/my/{pid}")
        self.assertEqual(len(it["tracks"]), 1)
        self.assertEqual(self.req("GET", f"/api/music/my/{pid}", user={"id": 6, "is_admin": False})[0], 400)
        self.hub.core.reg.set_state("user_playlists", "off", 1, force=True)
        self.assertEqual(self.req("GET", f"/api/music/my/{pid}")[0], 404)       # a switched-off idea is closed on the server
        self.assertEqual(self.req("GET", "/api/music/peaks/999")[0], 404)       # an unknown song
        st, t = self.req("GET", "/api/admin/music/tools", user={"id": 1, "is_admin": True})
        self.assertEqual((st, t["duplicates"], t["failed"]), (200, [], []))


class Wave5BotTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.hub.core.reg.set_many(["song_share_link", "playlist_share", "user_playlists"], "on", 1, with_deps=True)

    def test_share_links_in_start(self):
        from app.bot import Bot
        tid = song(self.hub, "שיר")
        bot = Bot(self.hub)

        async def go():
            await bot.handle({"update_id": 1, "message": {"chat": {"id": 2, "type": "private"}, "from": {"id": 2, "first_name": "a"},
                                                         "text": f"/start sg_{tid}_t30", "message_id": 1, "date": 0}})
        asyncio.run(go())
        sent = [c for c in self.hub.tg.calls if c[0] in ("copyMessage", "sendAudio", "sendMessage")]
        self.assertTrue(sent)


if __name__ == "__main__":
    unittest.main()
