"""2.32.0: scanning and accuracy engines - the score and the review queue, filter rules, context, templates, the same
file in many groups, IMDb ids, songs against Deezer, sets, full scans, joining and leaving, duplicates, quality order."""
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
from app.bot import Bot  # noqa: E402
from app.music.accuracy import classify  # noqa: E402
from app.tguser import store as tgstore  # noqa: E402
from app.tguser.governor import Governor  # noqa: E402
from app.tguser.history import GroupMessage  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


def run(c):
    return asyncio.run(c)


def put(db, chat, mid, name="", text="", kind="video", size=1500 * 2**20, duration=6000, sender=9, doc=0, w=1920, h=1080,
        grouped=0, reply=None):
    tgstore.upsert_group(db, chat, f"group {chat}")
    m = GroupMessage(id=mid, date="2024-01-01T00:00:00+00:00", ts=1700000000 + mid, sender_id=sender, sender_name="x", text=text,
                     reply_to=reply, kind=kind, chat_id=chat, file_name=name, size=size if kind != "photo" else 0,
                     mime="video/x-matroska" if kind != "photo" else "", duration=duration if kind != "photo" else 0,
                     doc_id=doc, grouped_id=grouped, width=w if kind != "photo" else 0, height=h if kind != "photo" else 0)
    tgstore.insert_batch(db, chat, [m])


def titles(hub):
    return {r["title_en"] or r["title"] for r in hub.db.q("SELECT title, title_en FROM movies")}


class AccuracyTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db = self.hub.db

    def build(self):
        return self.hub.movies.build(full=True)

    def test_not_movies_stay_out_and_unclear_go_to_review(self):
        put(self.db, -1, 1, "Inception.2010.1080p.BluRay.mkv")
        put(self.db, -1, 2, "Inception 2010 recap.mp4")
        put(self.db, -1, 3, "Interview with the director.mp4")
        put(self.db, -1, 4, "Screen_Recording_20240101.mp4", duration=120, size=5 * 2**20)
        put(self.db, -1, 5, "Dune.2021.trailer.mp4", duration=150, size=30 * 2**20)
        put(self.db, -1, 6, "The.Matrix.1999.mkv", duration=200, size=10 * 2**20, w=720, h=1280)   # short, small, vertical
        b = self.build()
        self.assertEqual(titles(self.hub), {"Inception"})
        q = self.hub.acc.pending("movie")
        self.assertEqual([x["msg_id"] for x in q], [6])                   # protected signals only: review, not refusal
        self.assertEqual({r["code"] for r in q[0]["reasons"]}, {"length_far", "tiny_size", "portrait"})
        self.assertGreaterEqual(b["accuracy"]["rejected"], 3)               # (the trailer is a "sample" already)
        self.assertIn("not_movie", b["accuracy"]["reasons"])
        self.assertIn("recording", b["accuracy"]["reasons"])

    def test_rule_reject_and_ignore(self):
        acc = self.hub.acc
        acc.set_rule("portrait", "reject")
        put(self.db, -1, 6, "The.Matrix.1999.mkv", duration=200, size=10 * 2**20, w=720, h=1280)
        self.build()
        self.assertEqual(acc.pending("movie"), [])
        acc.set_rule("portrait", "ignore")
        acc.set_rule("length_far", "ignore")
        acc.set_rule("tiny_size", "ignore")
        self.db.x("DELETE FROM review_queue")
        self.build()
        self.assertIn("The Matrix", titles(self.hub))

    def test_review_approve_title_and_learning(self):
        put(self.db, -1, 6, "The.Matrix.1999.mkv", duration=200, size=10 * 2**20, w=720, h=1280)
        put(self.db, -1, 7, "Heat.1995.mkv", duration=210, size=11 * 2**20, w=720, h=1280)
        self.build()
        q = self.hub.acc.pending("movie")
        self.assertEqual(len(q), 2)
        run(self.hub.acc.apply(q[0]["id"], 1, True, title="מטריקס 1999"))
        self.assertIn("מטריקס", " ".join(titles(self.hub)))
        run(self.hub.acc.apply(q[1]["id"], 1, False))                        # refused: the admin teaches
        put(self.db, -1, 8, "Alien.1979.mkv", duration=190, size=9 * 2**20, w=720, h=1280)
        self.build()
        self.assertEqual(self.hub.acc.pending("movie"), [])                  # the same signals in that group: refused
        self.assertNotIn("Alien", titles(self.hub))

    def test_context_poster_before_the_file(self):
        put(self.db, -1, 10, "", text="הסנדק | 1972 | דרמה", kind="photo")
        put(self.db, -1, 11, "file_9137.mkv")
        self.build()
        self.assertTrue(any("הסנדק" in t for t in titles(self.hub)), titles(self.hub))

    def test_same_file_in_many_groups_is_checked_once(self):
        put(self.db, -1, 1, "Inception.2010.1080p.mkv", doc=777)
        put(self.db, -2, 5, "IMG_2033.mkv", doc=777)                          # a bad name, but the same file
        self.build()
        mid = self.db.one("SELECT id FROM movies")["id"]
        self.assertEqual(self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE movie_id=?", (mid,))["c"], 2)
        self.assertEqual(len(titles(self.hub)), 1)

    def test_imdb_id_kept(self):
        put(self.db, -1, 1, "Movie.2019.mkv", text="Parasite 2019 tt6751668")
        self.build()
        self.assertEqual(self.db.one("SELECT imdb_id FROM movies")["imdb_id"], "tt6751668")

    def test_group_template(self):
        tpl = self.hub.movies.templates
        for i, (t, y) in enumerate((("Heat", 1995), ("Alien", 1979), ("Jaws", 1975))):
            tpl.learn(-5, f"🎬 סרט חדש | {t} | {y} | אקשן", t)
        self.assertEqual(tpl.get(-5)["idx"], 1)
        self.assertEqual(tpl.title_of(-5, "🎬 סרט חדש | Rocky | 1976 | דרמה"), "Rocky | 1976".split(" |")[0] + " 1976")

    def test_parts(self):
        from app.movies import parse as P
        self.assertEqual(P.parse("Kill.Bill.Part.2.2004.mkv")["part"], 2)
        self.assertEqual(P.parse("הסנדק חלק 1.mkv")["part"], 1)
        self.assertEqual(P.parse("Avatar CD1.mkv")["part"], 1)

    def test_scan_report_reasons(self):
        from app.jobs import accuracy_reasons
        out = accuracy_reasons({"accuracy": {"reasons": {"not_movie": 3}, "review": 2}})
        self.assertEqual(out["מילה ממילון \"לא סרט\""], 3)
        self.assertEqual(out["🔎 לתור הבדיקה"], 2)


class BotReviewTests(unittest.TestCase):
    def test_review_screen_and_approve(self):
        hub = make_hub()
        bot = Bot(hub)
        put(hub.db, -1, 6, "The.Matrix.1999.mkv", duration=200, size=10 * 2**20, w=720, h=1280)
        hub.movies.build(full=True)
        run(bot.handle({"update_id": 1, "message": {"message_id": 1, "chat": {"id": 1, "type": "private"}, "from": {"id": 1},
                                                    "text": "/review"}}))
        sent = [s for s in hub.tg.sent if "תור הבדיקה" in s[1]]
        self.assertTrue(sent)
        kb = sent[-1][2]["reply_markup"]["inline_keyboard"]
        data = next(b["callback_data"] for row in kb for b in row if "אשר" in b["text"])
        run(bot.handle({"update_id": 2, "callback_query": {"id": "c", "from": {"id": 1}, "data": data,
                                                           "message": {"chat": {"id": 1}, "message_id": 5}}}))
        self.assertIn("The Matrix", titles(hub))
        run(bot.handle({"update_id": 3, "message": {"message_id": 2, "chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                                                    "text": "/filters"}}))
        self.assertFalse(any("כללי סינון" in s[1] for s in hub.tg.sent if s[0] == 2))     # admins only


class QualityOrderTests(unittest.TestCase):
    def test_highest_first(self):
        hub = make_hub()
        for i, q in enumerate(("720p", "", "4K", "1080p", "480p", "1440p", "360p")):
            put(hub.db, -1, i + 1, f"Heat.1995.{q}.mkv" if q else "Heat.1995.mkv")
        hub.movies.build(full=True)
        mid = hub.db.one("SELECT id FROM movies")["id"]
        from app.restrict import as_viewer
        with as_viewer(1):
            it = hub.movies.item(mid)
        self.assertEqual([s["quality"] for s in it["sources"]], ["4K", "1440p", "1080p", "720p", "480p", "360p", ""])


class DupsTests(unittest.TestCase):
    def test_groups_delete_keeps_one_and_not_dup(self):
        hub = make_hub()
        put(hub.db, -1, 1, "Heat.1995.1080p.mkv", size=2 * 2**30)
        put(hub.db, -2, 1, "Heat.1995.1080p.x265.mkv", size=1 * 2**30)
        put(hub.db, -3, 1, "Alien.1979.720p.mkv", doc=5)
        put(hub.db, -4, 1, "Alien.1979.720p.copy.mkv", doc=5)
        hub.movies.build(full=True)
        d = hub.dups
        gs = d.groups()
        self.assertEqual(len(gs), 2)
        heat = next(g for g in gs if "Heat" in (g[0]["title"] or ""))
        ids = [x["id"] for x in heat]
        self.assertEqual(len(d.delete(ids, 1)), 1)
        left = hub.db.q(f"SELECT size FROM movie_sources WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))
        self.assertEqual([r["size"] for r in left], [2 * 2**30])               # the better copy stays
        self.assertEqual(d.delete([ids[0]], 1), [])                            # never the last copy
        alien = [x["id"] for x in next(g for g in d.groups())]
        d.not_dup(alien)
        self.assertEqual(d.groups(), [])                                       # not shown again

    def test_restricted_never_listed(self):
        hub = make_hub()
        put(hub.db, -1, 1, "Heat.1995.1080p.mkv")
        put(hub.db, -2, 1, "Heat.1995.1080p.b.mkv")
        hub.movies.build(full=True)
        hub.db.x("UPDATE movies SET rflags=1")
        hub.restrict.changed()
        self.assertEqual(hub.dups.groups(), [])


class MusicAccuracyTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(classify({"name": "AUD-20240101-WA0001.mp3", "duration": 200})[0], "reject")
        self.assertEqual(classify({"name": "PTT-20240101-WA0001.opus", "duration": 30})[0], "reject")
        self.assertEqual(classify({"title": "Song", "performer": "A", "duration": 30})[0], "reject")      # ringtone
        self.assertEqual(classify({"title": "סט חתונות 2024", "performer": "DJ", "duration": 3600})[0], "set")
        self.assertEqual(classify({"title": "Something", "performer": "A", "duration": 3600})[0], "review")
        self.assertEqual(classify({"title": "Song", "performer": "A", "duration": 200, "size": 6_000_000})[0], "song")

    def test_deezer_verify_fixes_swap_and_queues_misses(self):
        hub = make_hub()
        m = hub.music

        class DZ:
            async def search_tracks(self, q, n):
                if "Shape of You" in q and "Ed Sheeran" in q and q.index("Ed Sheeran") < q.index("Shape of You"):
                    return [{"deezer_id": 1, "title": "Shape of You", "artist": "Ed Sheeran", "duration": 234,
                             "album": "÷", "cover": "c"}]
                return []
        m.dz = DZ()
        r1 = run(m.acc.take(-9, {"msg_id": 1, "title": "Ed Sheeran", "performer": "Shape of You", "duration": 233, "name": ""}))
        self.assertEqual(r1[0], "added")
        row = hub.db.one("SELECT title, artist, album FROM music_tracks WHERE id=?", (r1[1],))
        self.assertEqual((row["title"], row["artist"], row["album"]), ("Shape of You", "Ed Sheeran", "÷"))
        r2 = run(m.acc.take(-9, {"msg_id": 2, "title": "Unknown", "performer": "Nobody", "duration": 200, "name": ""}))
        self.assertEqual(r2[0], "review")
        self.assertEqual(hub.acc.counts().get("song"), 1)
        r3 = run(m.acc.take(-9, {"msg_id": 3, "title": "מחרוזת ים תיכוני", "performer": "x", "duration": 4000, "name": ""}))
        self.assertEqual(r3[0], "set")
        self.assertEqual([s["id"] for s in m.acc.sets()], [r3[1]])
        q = hub.acc.pending("song")[0]
        hub.acc.decide_item(q["id"], 1, True, title="Nobody - Unknown")
        tid = run(m.acc.approved(q["id"]))
        self.assertEqual(hub.db.one("SELECT title FROM music_tracks WHERE id=?", (tid,))["title"], "Unknown")


class FakeFull:
    def __init__(self, n, flood_at=None):
        self.n, self.flood_at = n, flood_at

    async def iter_messages(self, ent, filter=None, reverse=True, offset_id=0, wait_time=0, **kw):
        for i in range(offset_id + 1, self.n + 1):
            if self.flood_at == i:
                self.flood_at = None
                raise ConnectionError("blip")
            yield SimpleNamespace(id=i, date=__import__("datetime").datetime(2024, 1, 1), message="", text="",
                                  sender_id=1, sender=None, reply_to_msg_id=None, action=None, photo=None, voice=None,
                                  audio=None, sticker=None, poll=None, video=True, document=None, media=None,
                                  file=SimpleNamespace(name=f"Movie{i}.2020.mkv", size=900 * 2**20, mime_type="video/x-matroska",
                                                       duration=5400),
                                  grouped_id=None)


class FullScanTests(unittest.TestCase):
    def test_resumes_and_counts(self):
        hub = make_hub()
        g2 = hub.g2
        fake = FakeFull(450, flood_at=230)
        tgu = hub.tguser
        tgu.configured = lambda: True

        async def client():
            return fake

        async def peer(cid):
            return cid

        async def counters(cid):
            return {"video": 450, "doc": 0}
        tgu.client, tgu.peer, tgu.counters = client, peer, counters
        g2.set_fullscan(-50, True)

        async def go():
            j = g2.start_fullscan(1, -50)
            await j.task
            return j
        import app.groups_v232 as G
        orig = G.asyncio.sleep

        async def fast(s):
            await orig(0)
        G.asyncio.sleep = fast
        try:
            j = run(go())
        finally:
            G.asyncio.sleep = orig
        self.assertEqual(j.status, "done", j.result)
        st = g2.fullscan_state(-50)
        self.assertTrue(st["complete"])
        self.assertEqual(st["pct"], 100)
        self.assertEqual(hub.db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=-50")["c"], 450)


class GovernorParallelTests(unittest.TestCase):
    def test_two_scans_together_and_a_long_wait_stops_and_tells(self):
        hub = make_hub()
        notes = []

        async def note(t):
            notes.append(t)
        hub.governor = Governor(notify=note, sleep=lambda s: asyncio.sleep(0))

        class FloodWaitError(Exception):
            seconds = 900

        class C:
            def __init__(self):
                self.calls = 0

            async def _call(self, sender, request, ordered=False):
                self.calls += 1
                if self.calls == 3:
                    raise FloodWaitError()
                return []
        c = C()
        hub.governor.wrap(c)
        running, peak = [], [0]

        async def scan_media(cid, progress=None, sleep=None):
            running.append(cid)
            peak[0] = max(peak[0], len(running))
            try:
                for _ in range(3):
                    await c._call(None, object())
                    await asyncio.sleep(0.01)
            finally:
                running.remove(cid)
            return 0
        tgu = hub.tguser
        tgu.configured = lambda: True
        tgu.scan_media = scan_media
        tgstore.upsert_group(hub.db, -1, "A")
        tgstore.upsert_group(hub.db, -2, "B")

        async def build_async(full=False):
            return {}
        hub.movies.build_async = build_async

        async def go():
            a = hub.jobs.start_media_scan(1, -1)
            b = hub.jobs.start_media_scan(1, -2)
            await asyncio.gather(a.task, b.task, return_exceptions=True)
            return a, b
        a, b = run(go())
        self.assertEqual(peak[0], 2)                                        # together
        self.assertTrue(notes and "נעצרו" in notes[0])                      # the admin is told
        self.assertIn("failed", (a.status, b.status))
        failed = a if a.status == "failed" else b
        self.assertIn("להמתין", failed.result)


class JoinLeaveTests(unittest.TestCase):
    def test_links_from_sources_and_daily_cap(self):
        hub = make_hub()
        put(hub.db, -1, 1, "", text="הצטרפו גם: https://t.me/+AbCdEfGh123 ו-t.me/moviesgroupil", kind="text")
        n = hub.g2.collect_links()
        self.assertEqual(n, 2)
        links = {r["link"] for r in hub.db.q("SELECT link FROM join_queue")}
        self.assertIn("https://t.me/+AbCdEfGh123", links)
        joined = []

        async def join(link):
            joined.append(link)
            return -700, "קבוצה"

        async def limit():
            return 100, 500
        hub.g2.scanner().join = join
        hub.g2.account_limit = limit
        hub.features.set_cfg("auto_join", per_day=1)
        run(hub.g2.join_next())
        run(hub.g2.join_next())
        self.assertEqual(len(joined), 1)                                    # one a day here

    def test_never_leaves_a_group_it_depends_on(self):
        hub = make_hub()
        old = time.time() - 400 * 86400
        put(hub.db, -1, 1, "Heat.1995.1080p.mkv")
        hub.movies.build(full=True)
        hub.db.x("UPDATE tg_groups SET last_ts=?, synced_at=? WHERE chat_id=-1", (old, old))
        tgstore.upsert_group(hub.db, -2, "dead and empty")
        hub.db.x("UPDATE tg_groups SET last_ts=?, synced_at=? WHERE chat_id=-2", (old, old))
        ids = [g["chat_id"] for g in hub.g2.leave_candidates()]
        self.assertNotIn(-1, ids)                                           # its movie is only there
        self.assertIn(-2, ids)


class LiveTests(unittest.TestCase):
    def test_new_file_builds_soon(self):
        hub = make_hub()
        built = []

        async def build_async(full=False):
            built.append(1)
            return {}

        async def enrich(limit=None):
            return {}
        hub.movies.build_async, hub.movies.enrich = build_async, enrich
        import app.groups_v232 as G
        orig = G.asyncio.sleep

        async def fast(s):
            await orig(0)

        async def go():
            G.asyncio.sleep = fast
            try:
                await hub.g2.on_live(-1, SimpleNamespace(kind="video"))
                await hub.g2._build_task
            finally:
                G.asyncio.sleep = orig
        run(go())
        self.assertEqual(built, [1])


if __name__ == "__main__":
    unittest.main()
