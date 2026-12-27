"""2.51.1: adult titles stay in the queue until something can bring them (they were dropped after one try), queue rows of
the adult / private group use the accounts, a storage place the scan account is not in no longer makes it skip the source
group, and "🔞 למה לא נשלח למבוגרים?" says what stops it."""
import asyncio
import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.posts, self.vc = self.hub.db, self.hub.vault_posts, self.hub.vault_copy


class QueueTests(Base):
    def queue(self, tkey, mid):
        self.db.x("INSERT INTO vp_queue(tkey,movie_id,prio,added) VALUES(?,?,1,?)", (tkey, mid, time.time()))

    def test_adult_title_stays_until_it_can_come(self):
        mid, _ = add_title(self.db, "למבוגרים", file_row=False)
        self.queue("a", mid)
        self.queue("v", mid)
        calls = []

        async def place(tkey, m, bridge=False, bulk=None):
            calls.append((tkey, bulk))
            return 0
        with mock.patch.object(self.posts, "place_title", side_effect=place), mock.patch.object(self.posts, "parallel", return_value=False):
            run(self.posts.run_queue(limit=10))
        self.assertIn(("a", True), calls)                                     # the accounts may forward for it
        self.assertIn(("v", None), calls)                                     # (no bulk passed: as before)
        self.assertTrue(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='a' AND movie_id=?", (mid,)))
        self.assertIsNone(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='v' AND movie_id=?", (mid,)))

    def test_whole_adult_title_leaves_the_queue(self):
        mid, sids = add_title(self.db, "שלם", file_row=False)
        for sid in sids:
            self.db.x("INSERT INTO vp_files(tkey, source_id, movie_id, post, msg_id, chat_id, added) VALUES('a',?,?,?,5,-300,1)",
                      (sid, mid, mid))
        self.queue("a", mid)
        with mock.patch.object(self.posts, "place_title", mock.AsyncMock(return_value=0)), \
                mock.patch.object(self.posts, "parallel", return_value=False):
            run(self.posts.run_queue(limit=10))
        self.assertIsNone(self.db.one("SELECT 1 FROM vp_queue WHERE tkey='a'"))


class ForwardTests(Base):
    def test_storage_place_unreachable_does_not_skip_the_source(self):
        class SU:
            async def client(self):
                return object()

            async def peer(self, chat):
                if chat == -300:
                    raise ValueError("Could not find the input entity")
                return chat
        t = {"key": "a", "chat_id": -300, "topics": {}}
        run_ = [{"chat_id": -1001, "msg_id": 5, "id": 1}]
        with mock.patch.object(self.hub.g2, "scan_user", SU(), create=True), \
                mock.patch.object(self.vc, "personal_ok", return_value=True), \
                mock.patch.object(self.vc, "_forward_personal", mock.AsyncMock(return_value=[("s", 9)])) as fp:
            got = run(self.vc.forward_run(t, run_, 0, [""], acct="scan"))
        self.assertEqual(got, [("s", 9)])                                      # the personal account did it
        fp.assert_awaited()
        self.assertTrue(self.vc.can_forward_from(-1001))                       # the source group is not blamed
        self.assertGreater(float(self.db.meta_get("bulk:noto:-300")), time.time())
        with mock.patch.object(self.vc, "personal_ok", return_value=False):
            self.assertIsNone(run(self.vc.forward_run(t, run_, 0, [""], acct="scan")))


class WhyTests(Base):
    def adult(self):
        return [mock.patch.object(self.hub.adult, "vault", return_value={"chat_id": -300, "chat_type": "supergroup", "title": "18+",
                                                                         "topics": {}}),
                mock.patch.object(self.posts, "target", side_effect=lambda k: {"key": "a", "chat_id": -300, "topics": {}}
                                  if k == "a" else None)]

    def test_slow_speed_is_the_reason(self):
        ps = self.adult()
        for p in ps:
            p.start()
        try:
            with mock.patch("app.features.on", side_effect=lambda k: True), \
                    mock.patch.object(self.hub.speed, "preset", return_value="slow"):
                text = self.hub.crew.adult_why()
        finally:
            for p in ps:
                p.stop()
        self.assertIn("❗ הסיבה העיקרית: המהירות היא 🐢", text)
        self.assertIn("ממתינים לקבוצת המבוגרים", text)

    def test_nothing_stops_it(self):
        ps = self.adult()
        for p in ps:
            p.start()
        try:
            self.db.meta_set("scanfollow:place:-300", "-300:x")
            with mock.patch("app.features.on", side_effect=lambda k: True), \
                    mock.patch.object(self.hub.speed, "preset", return_value="max"), \
                    mock.patch.object(self.hub.speed, "halted", return_value=False), \
                    mock.patch.object(self.vc, "scan_ok", return_value=True), \
                    mock.patch.object(self.vc, "personal_ok", return_value=True), \
                    mock.patch.object(self.vc, "fwd_left_today", return_value=100), \
                    mock.patch.object(self.hub.g2.scan_user, "configured", return_value=True):
                text = self.hub.crew.adult_why()
        finally:
            for p in ps:
                p.stop()
        self.assertIn("✅ אין שום דבר שעוצר", text)
        self.assertNotIn("❌", text)

    def test_the_button_only_for_the_owner(self):
        with mock.patch.object(self.hub.crew, "adult_why", return_value="דוח"):
            run(self.hub.crew.callback(5, 7, "crew:why", "cb", None))
            self.assertFalse([s for s in self.hub.tg.sent if s[1] == "דוח"])
            with mock.patch.object(self.hub.crew, "adult_ok", return_value=True):
                run(self.hub.crew.callback(777, 7, "crew:why", "cb", None))
        self.assertTrue([s for s in self.hub.tg.sent if s[1] == "דוח"])


class TitleConflictTests(Base):
    """A file of a TV show posted under a film's caption was put under the film (screenshot: "ערב טוב עם גיא פינס" as
    "משולש מסוכן")."""
    FN = "ז.מ ערב טוב עם גיא פינס 6ע פ113 430p.mkv"
    CAP = "משולש מסוכן (1992)\nז.מ ערב טוב עם גיא פינס 6ע פ113 430p.mkv"

    def test_the_file_says_what_it_is(self):
        from app.movies import parse as P
        p = P.parse(self.FN, self.CAP)
        self.assertEqual((p["title"], p["type"], p["season"], p["episode"], p["year"]), ("ערב טוב עם גיא פינס", "series", 6, 113, 0))

    def test_the_same_title_in_both_is_unchanged(self):
        from app.movies import parse as P
        self.assertEqual(P.parse("Final.Analysis.1992.720p.mkv", "משולש מסוכן (1992)")["title_he"], "משולש מסוכן")
        self.assertEqual(P.parse("הנוקמים סוף המשחק 2019.mkv", "הנוקמים: סוף המשחק (2019)")["title"], "הנוקמים: סוף המשחק")
        p = P.parse("פאודה עונה 3 פרק 4.mkv", "פאודה")
        self.assertEqual((p["title"], p["season"], p["episode"]), ("פאודה", 3, 4))

    def test_the_second_screenshot(self):
        """"ז.מ מלחמת איראן ישראל 1ע פ2" and "זירה מדינה נינג'ה ישראל 4ע פ3" under "הקרב הראשון (2018)", "זירה מדינה 2013 BluRay
        1080p למחוץ" under "הכל יחסים (2012)"; "נתי מדיה הכל יחסים ח1" really is "הכל יחסים"."""
        from app.movies import parse as P
        tag = [("זירה", "מדינה")]
        p = P.parse("ז.מ מלחמת איראן ישראל 1ע פ2 360p.mkv", "הקרב הראשון (2018)")
        self.assertEqual((p["title"], p["season"], p["episode"]), ("מלחמת איראן ישראל", 1, 2))
        p = P.parse("זירה מדינה נינג'ה ישראל 4ע פ3 360p.mkv", "הקרב הראשון (2018)", tag)
        self.assertEqual((p["title"], p["season"], p["episode"]), ("נינג'ה ישראל", 4, 3))
        p = P.parse("זירה מדינה 2013 BluRay 1080p למחוץ.mkv", "הכל יחסים (2012)", tag)
        self.assertEqual((p["title"], p["year"], p["type"]), ("למחוץ", 2013, "movie"))
        self.assertEqual(P.parse("נתי מדיה הכל יחסים ח1.avi", "הכל יחסים (2012)")["title"], "הכל יחסים")
        self.assertEqual(P.parse("סרט מדובב.mkv", "מלך האריות (1994)")["title"], "מלך האריות")      # generic words

    def test_a_groups_tag_is_learned(self):
        from app.title_fix import TitleFix
        ws = ["למחוץ", "נינג'ה ישראל 4ע פ3", "האח הגדול", "הכוכב הבא", "מלחמת הכוכבים", "שומר החומות", "אהבה בשחקים", "המלך האריה",
              "הנוקמים", "מטריקס"]
        self.assertEqual(TitleFix.find_tags([f"זירה מדינה {w} 1080p.mkv" for w in ws]), [("זירה", "מדינה")])
        self.assertEqual(TitleFix.find_tags([f"{w} 2019 1080p.mkv" for w in ws]), [])
        self.assertEqual(TitleFix.find_tags([f"פאודה עונה 1 פרק {i}.mkv" for i in range(1, 20)]), [])   # one show: not a tag
        for i, w in enumerate(ws):
            self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name) VALUES(-1006,?,1,'d','','file',?)",
                      (i + 1, f"זירה מדינה {w} 1080p.mkv"))
        tf = self.hub.titlefix
        self.assertEqual(tf.learn(-1006), [("זירה", "מדינה")])
        tf._tags.clear()
        self.assertEqual(tf.tags_for(-1006), [("זירה", "מדינה")])
        self.assertEqual(self.hub.movies._group_tags(-1006), [("זירה", "מדינה")])

    def test_switch_off_as_before(self):
        from app.movies import parse as P
        with mock.patch("app.features.on", side_effect=lambda k: k != "title_conflict_he"):
            self.assertEqual(P.parse(self.FN, self.CAP)["title"], "משולש מסוכן")

    def test_the_wrong_file_is_moved_and_its_copy_deleted(self):
        db = self.db
        mid, _ = add_title(db, "משולש מסוכן", file_row=False, chat=-1004)
        db.x("DELETE FROM movie_sources WHERE movie_id=?", (mid,))
        db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name,size,mime) VALUES(-1004,77,1,'d',?,?,?,?,?)",
             (self.CAP, "file", self.FN, 170 * 2**20, "video/x-matroska"))
        sid = db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,size,quality,season,episode,ts) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "g:-1004:77", "grp", -1004, 77, 0, self.FN, 1, "", 0, 0, 1))
        db.x("INSERT INTO vp_files(tkey, source_id, movie_id, post, msg_id, chat_id, added) VALUES('a',?,?,?,555,-300,1)", (sid, mid, mid))
        tf = self.hub.titlefix
        tf.sleep = mock.AsyncMock()
        self.assertEqual([r["sid"] for r in tf.candidates()], [sid])
        res = run(tf.run())
        self.assertEqual(res["files"], 1)
        self.assertIn(("deleteMessage", {"chat_id": -300, "message_id": 555}), self.hub.tg.calls)
        self.assertIsNone(db.one("SELECT 1 FROM vp_files WHERE source_id=?", (sid,)))
        s2 = db.one("SELECT m.title, m.type, s.season, s.episode FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                    "WHERE s.ref='g:-1004:77'")
        self.assertEqual((s2["type"], s2["season"], s2["episode"]), ("series", 6, 113))
        self.assertIn("פינס", s2["title"])
        self.assertEqual(tf.candidates(), [])                                  # nothing left to fix
        self.assertEqual(db.meta_get("titlefix:v2"), "1")


class TaskTests(Base):
    """2.51.1: long actions run in the background and show in 📋 המשימות שלי, with one message at the end."""

    def jobs(self):
        from app.jobs import Jobs
        self.hub.jobs = Jobs(self.hub)
        return self.hub.jobs

    def test_a_task_runs_shows_progress_and_ends_with_one_message(self):
        jobs = self.jobs()
        seen = []

        async def body(say):
            await say("🤖 יוצר בוט עוזר 3 מתוך 7…")
            seen.append(jobs.list(777)[0])
            return "נוצרו 7 בוטים"

        async def go():
            job = jobs.start_task(777, "bots", "7 בוטים עוזרים", body)
            await job.task
            return job
        job = run(go())
        self.assertEqual(job.status, "done")
        self.assertEqual(seen[0]["progress"], round(3 / 7, 4))
        self.assertIsNone(job.card)                                            # no card in the chat
        self.assertTrue(any("נוצרו 7 בוטים" in m[1] for m in self.hub.tg.sent))
        self.assertIn("יצירת בוטים עוזרים", jobs.list_frame(777).text)

    def test_a_hebrew_error_is_the_tasks_reason(self):
        from app.storage_crew import CrewError
        jobs = self.jobs()

        async def body(say):
            raise CrewError("צריך חשבון מחובר")

        async def go():
            job = jobs.start_task(777, "bots", "x", body)
            await job.task
            return job
        job = run(go())
        self.assertEqual(job.status, "failed")
        self.assertIn("צריך חשבון מחובר", job.result)

    def test_crew_actions_use_tasks(self):
        self.jobs()
        crew = self.hub.crew
        with mock.patch.object(self.hub.jobs, "start_task", return_value=mock.Mock(active=True)) as st:
            run(crew.callback(777, 777, "crew:make:7", "cb", None))
            with mock.patch.object(crew, "accounts", return_value=[("me", object())]):
                run(crew.callback(777, 777, "crew:max", "cb", None))      # one bots task at a time: refused
                crew._job = None
                run(crew.callback(777, 777, "crew:max", "cb", None))
            an = self.hub.anon
            with mock.patch.object(an, "apply", mock.AsyncMock(return_value={})):
                run(crew.callback(777, 777, "crew:anon", "cb", None))
        kinds = [c.args[1] for c in st.call_args_list]
        self.assertEqual(kinds, ["bots", "bots", "anon"])
        self.assertTrue(any("ההתקדמות ב-📋 המשימות שלי" in m[1] for m in self.hub.tg.sent))

    def test_the_update_runs_as_a_task(self):
        self.jobs()
        ui = self.hub.bot.update_ui if hasattr(self.hub, "bot") and hasattr(self.hub.bot, "update_ui") else None
        if ui is None:
            from app.update_ui import UpdateUI
            ui = UpdateUI.__new__(UpdateUI)
            ui.hub, ui.tg = self.hub, self.hub.tg
            ui.say = mock.AsyncMock()
        with mock.patch.object(self.hub.jobs, "start_task") as st:
            run(ui._install(777, 777, {"version": "9.9.9"}, False))
        self.assertEqual(st.call_args.args[1], "update")
        self.assertIn("9.9.9", st.call_args.args[2])


class SlowAdultTests(Base):
    def test_at_slow_the_scan_account_still_sends_to_adults(self):
        posts, vc = self.posts, self.vc
        calls = []

        async def place(tkey, mid, bridge=False, bulk=None):
            calls.append((tkey, vc.scan_ok(), vc.batch_for("scan")))
            return 1
        ts = [{"key": "v", "chat_id": -1009, "topics": {}, "layout": "group"}, {"key": "a", "chat_id": -300, "topics": {}, "layout": "group"},
              {"key": "o", "chat_id": -301, "topics": {}, "layout": "group"}]
        with mock.patch.object(self.hub.speed, "preset", return_value="slow"), \
                mock.patch.object(self.hub.speed, "halted", return_value=False), \
                mock.patch.object(self.hub.g2.scan_user, "configured", return_value=True), \
                mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(vc, "fwd_left_today", return_value=500), \
                mock.patch.object(vc, "personal_ok", return_value=False), \
                mock.patch.object(posts, "targets", return_value=ts), \
                mock.patch.object(vc, "waiting_in", side_effect=lambda t, n: list(range(1, n + 1))), \
                mock.patch.object(posts, "huge", return_value=False), \
                mock.patch.object(posts, "place_title", side_effect=place):
            n = run(vc.run_places(40))
            self.assertFalse(vc.scan_ok())                                     # outside the adult round: 🐢 as before
        self.assertEqual(n, 10)                                                # 10 a round at 🐢
        self.assertEqual({c[0] for c in calls}, {"a"})                         # not the private group
        self.assertTrue(all(c[1] and c[2] == 10 for c in calls))


if __name__ == "__main__":
    unittest.main()
