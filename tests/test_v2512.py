"""2.51.2: the scan account's own groups are read too; the file's name comes first (Hebrew with the uploader's words left
out, and English names: a title found only by the caption's name is not taken when its English name is another)."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from tests.test_v234 import Fast, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db = self.hub.db


class FileNameFirstTests(Base):
    def test_third_screenshot(self):
        from app.movies import parse as P
        p = P.parse("אם משהו קורה 2020 1080p אני אוהבת אותך.mkv", "גרימסבי (2016)")
        self.assertEqual((p["title"], p["year"]), ("אם משהו קורה אני אוהבת אותך", 2020))
        self.assertEqual(P.parse("נריה סרטים הדיבוק.avi", "גרימסבי (2016)")["title"], "הדיבוק")
        self.assertEqual(P.parse("נתי מדיה הכל יחסים ח1.avi", "הכל יחסים (2012)")["title"], "הכל יחסים")

    def test_same_words(self):
        from app.movies import parse as P
        self.assertTrue(P.same_words("Final Analysis", "Final Analysis"))
        self.assertTrue(P.same_words("The Brothers Grimsby", "Grimsby"))
        self.assertFalse(P.same_words("Avengers", "Grimsby", "The Brothers Grimsby"))

    def test_english_file_name_is_not_put_under_the_captions_film(self):
        db = self.db
        mv = self.hub.movies
        db.x("INSERT INTO movies(key,type,title,title_en,orig_title,year,added) VALUES('movie:גרימסבי:2016','movie','גרימסבי','Grimsby',"
             "'Grimsby',2016,1)")
        gid = db.one("SELECT id FROM movies WHERE key='movie:גרימסבי:2016'")["id"]
        db.x("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES('movie:גרימסבי:2016',?)", (gid,))
        db.x("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES('movie:גרימסבי',?)", (gid,))

        def put(fname, cap, msg):
            r = {"chat_id": -1005, "msg_id": msg, "ts": 1, "text": cap, "kind": "video", "file_name": fname, "size": 900 * 2**20,
                 "mime": "video/mp4", "duration": 5400, "sender_id": 0, "reply_to": 0, "doc_id": 0, "grouped_id": 0,
                 "width": 0, "height": 0}
            with db._lock:
                cur = db.conn.cursor()
                mid = mv._from_group_row(cur, r)
                db.conn.commit()
            return mid
        with mock.patch("app.features.on", side_effect=lambda k: k not in ("movie_accuracy",)), \
                mock.patch.object(self.hub, "acc", None, create=True):
            a = put("The.Avengers.2016.1080p.mkv", "גרימסבי (2016)", 1)
            b = put("Grimsby.2016.1080p.mkv", "גרימסבי (2016)", 2)
        self.assertNotEqual(a, gid)                                            # another film: not under Grimsby
        self.assertEqual(b, gid)                                               # the same film in English: under it


class ScanGroupsTests(Base):
    def setup(self, dialogs):
        sg = self.hub.scangroups
        su = SimpleNamespace(configured=lambda: True, list_groups=mock.AsyncMock(return_value=dialogs))
        jobs = SimpleNamespace(start_sync=mock.Mock())
        return sg, su, jobs

    def test_new_groups_are_read_by_the_scan_account(self):
        self.db.x("INSERT INTO tg_groups(chat_id, title) VALUES(-1001, 'ידועה')")
        dialogs = [{"id": -1001, "title": "ידועה"}, {"id": -1002, "title": "חדשה"}, {"id": -1009, "title": "המחסן"},
                   {"id": 55, "title": "פרטי"}, {"id": -1003, "title": "עוד אחת"}]
        dialogs.append({"id": -1004, "title": "גם בחשבון האישי"})
        sg, su, jobs = self.setup(dialogs)
        with mock.patch.object(sg, "su", return_value=su), mock.patch.object(self.hub, "jobs", jobs, create=True), \
                mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(sg, "personal_ids", mock.AsyncMock(return_value={-1004, -1001})), \
                mock.patch.object(self.hub.s, "admin_ids", {777}):
            n = run(sg.round())
            again = run(sg.round())
        self.assertEqual(n, 2)
        self.assertEqual(again, 0)                                             # started before: not again
        self.assertEqual([c.args for c in jobs.start_sync.call_args_list], [(777, "-1002"), (777, "-1003")])   # not -1004
        self.assertTrue(all(c.kwargs == {"via": "scan"} for c in jobs.start_sync.call_args_list))
        with mock.patch.object(sg, "su", return_value=su), mock.patch("app.features.on", side_effect=lambda k: True):
            self.assertIn("חבר ב-6 קבוצות", sg.line())
            self.assertIn("2 מהן גם בחשבון האישי", sg.line())

    def test_personal_account_unreachable_nothing_new(self):
        sg, su, jobs = self.setup([{"id": -1002, "title": "x"}])
        with mock.patch.object(sg, "su", return_value=su), mock.patch.object(self.hub, "jobs", jobs, create=True), \
                mock.patch("app.features.on", side_effect=lambda k: True), \
                mock.patch.object(sg, "personal_ids", mock.AsyncMock(return_value=None)), \
                mock.patch.object(self.hub.s, "admin_ids", {777}):
            self.assertEqual(run(sg.round()), 0)
        jobs.start_sync.assert_not_called()

    def test_off_or_no_scan_account(self):
        sg, su, jobs = self.setup([{"id": -1002, "title": "x"}])
        with mock.patch.object(sg, "su", return_value=SimpleNamespace(configured=lambda: False)), \
                mock.patch.object(self.hub, "jobs", jobs, create=True):
            self.assertEqual(run(sg.round()), 0)
        jobs.start_sync.assert_not_called()

    def test_sync_job_reads_with_the_scan_account(self):
        from app.jobs import Jobs
        jobs = Jobs(self.hub)
        jobs.tg = self.hub.tg
        su = SimpleNamespace(configured=lambda: True,
                             sync_group=mock.AsyncMock(return_value=(SimpleNamespace(fetched=0, stored=0, first_date="", last_date="",
                                                                                     flood_waits=0, retries=0, stopped=False),
                                                                     {"title": "חדשה", "total": 0, "chat_id": -1002})))
        with mock.patch.object(self.hub.g2, "scan_user", su, create=True), \
                mock.patch.object(self.hub.movies, "build_async", mock.AsyncMock(return_value={})):
            async def go():
                job = jobs.start_sync(777 if 777 in self.hub.s.admin_ids else sorted(self.hub.s.admin_ids)[0], "-1002", via="scan")
                await job.task
            run(go())
        su.sync_group.assert_awaited()


class RulesTests(Base):
    """"ובסידור מחדש שיסדר גם את אלה": a post built by older rules is built again; only the current rules count as done."""

    def test_older_rules_are_built_again(self):
        from app.vault_posts import DONE_RULES, TitlePosts
        db = self.db
        db.x("INSERT INTO vp_posts(tkey, movie_id, chat_id, post_id, layout) VALUES('v', 1, -5, 50, 2), ('v', 2, -5, 51, 2)")
        db.x("INSERT OR REPLACE INTO vp_done(tkey, movie_id, at, ver) VALUES('v', 1, 1, ''), ('v', 2, 1, ?)", (DONE_RULES,))
        TitlePosts(self.hub)                                                   # the next start: the old mark is dropped
        self.assertFalse(self.hub.vault_posts.is_done("v", 1))
        self.assertTrue(self.hub.vault_posts.is_done("v", 2))
        with mock.patch.object(self.hub.vault_posts, "targets", return_value=[{"key": "v", "chat_id": -5, "topics": {}, "layout": "group"}]):
            self.assertEqual(self.hub.crew.rebuild_all(), 1)
        self.assertEqual(db.one("SELECT layout FROM vp_posts WHERE movie_id=1")["layout"], 1)

    def test_a_new_mark_carries_the_rules(self):
        from app.vault_posts import DONE_RULES
        self.hub.vault_posts.mark_done("v", 9)
        self.assertEqual(self.db.one("SELECT ver FROM vp_done WHERE movie_id=9")["ver"], DONE_RULES)


class CaptionTests(Base):
    def test_bare_short_links_and_year_seasons(self):
        from app.caption_clean import strip_links
        from app.movies import parse as P
        cap = "עובדה - עונה 28 פרק 7\n\nאיכות: 720p\n\nערוץ סרטים וסדרות לצפייה ישירה:\n⏩ solo.to/natimedia ⏪"
        self.assertNotIn("solo.to", strip_links(cap))
        self.assertIn("עובדה - עונה 28 פרק 7", strip_links(cap))
        self.assertEqual(strip_links("Final.Analysis.1992.mkv"), "Final.Analysis.1992.mkv")
        self.assertEqual(strip_links("5.5 דירוג"), "5.5 דירוג")
        self.assertEqual(strip_links("bit.ly/abc"), "")
        self.assertEqual(P.parse("", "רקסי המלך 《2019》 - מדובב - ISrTeLeG -")["title"], "רקסי המלך")      # other brackets
        p = P.parse("", "עובדה - עונה 2026 פרק 6")
        self.assertEqual((p["title"], p["season"], p["episode"]), ("עובדה", 2026, 6))


if __name__ == "__main__":
    unittest.main()
