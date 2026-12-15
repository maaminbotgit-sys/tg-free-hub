"""Wave 7 parts C + D (2.19.0): more admin tools and statistics."""
import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS_C = ["admin_home_cards", "admin_todo_queue", "admin_user_lookup", "admin_user_card", "admin_user_notes", "admin_user_tags",
          "targeted_broadcast", "scheduled_broadcast", "broadcast_drafts", "broadcast_preview", "broadcast_progress", "purge_blocked_users",
          "jobs_board", "scan_history", "catalog_diff", "bulk_edit", "bulk_find_replace", "saved_filters", "review_mark_seen",
          "release_notes_admin", "link_health_scan", "log_download", "view_as_user", "time_based_access", "demo_mode", "new_user_template",
          "admin_quick_actions", "admin_id_search"]
KEYS_D = ["top_watched", "peak_hours", "retention_chart", "join_source", "top_searches", "wanted_no_file", "send_success_rate",
          "cost_per_user", "weekly_trends", "monthly_report_export"]
KEYS = KEYS_C + KEYS_D


def run(c):
    return asyncio.run(c)


def movie(db, title, hidden=0):
    return db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added,hidden) VALUES(?,?,?,?,?,1,?,?)",
                (f"movie:{title}", "movie", title, 2020, 7.0, time.time(), hidden))


class MoreTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.m = self.hub.more
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS + ["broadcast", "users_panel", "catalog_editor", "personal_quota", "user_block", "my_list"], "on", 1,
                                   with_deps=True)
        for uid, name in ((5, "דנה"), (6, "יוסי")):
            self.hub.community.seen(uid, {"first_name": name})

    def test_all_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    def test_todo_and_seen(self):
        self.db.x("INSERT INTO movie_requests(user_id,query,ts) VALUES(5,'סרט חסר',?)", (time.time(),))
        mid = movie(self.db, "פגום")
        self.db.x("INSERT INTO broken_reports(source_id,movie_id,user_id,ts) VALUES(1,?,5,?)", (mid, time.time()))
        items = self.m.todo()
        kinds = {x["kind"] for x in items}
        self.assertTrue({"request", "broken"} <= kinds)
        req = next(x for x in items if x["kind"] == "request")
        self.m.todo_done("request", req["ref"])
        self.assertNotIn("request", {x["kind"] for x in self.m.todo()})
        with self.assertRaises(ValueError):
            self.m.todo_done("nope", "1")
        cards = {c["key"]: c for c in self.m.home()}
        self.assertEqual(cards["broken"]["value"], 1)
        self.assertEqual(cards["new_users"]["value"], 2)

    def test_review_unseen(self):
        r = {"no_poster": [{"id": 1, "title": "א"}, {"id": 2, "title": "ב"}], "guessed": [], "suspicious": []}
        self.m.todo_done("no_poster", "1")
        self.assertEqual([x["id"] for x in self.m.review_unseen(r)["no_poster"]], [2])

    def test_tags_targets_and_search(self):
        self.assertEqual(self.m.set_tags(5, ["VIP", "בודקים", "VIP", " "]), sorted(["VIP", "בודקים"]))
        self.assertEqual(self.hub.admin.bc_targets("tag:VIP"), [5])
        self.assertEqual([u["id"] for u in self.hub.admin.users("#VIP")], [5])
        self.assertEqual(self.hub.admin.users("#VIP")[0]["tags"], sorted(["VIP", "בודקים"]))
        self.assertEqual(sorted(self.hub.admin.bc_targets("new7")), [5, 6])
        self.hub.core.reg.set_many(["targeted_broadcast"], "off", 1)
        with self.assertRaises(ValueError):
            self.hub.admin.bc_create("שלום", "tag:VIP")
        self.assertTrue(self.hub.admin.bc_create("שלום", "admins"))

    def test_schedule_drafts_preview(self):
        bid = self.hub.admin.bc_create("טיוטה", "admins", 1)
        self.assertEqual(self.m.drafts()[0]["id"], bid)
        self.m.edit_draft(bid, "טיוטה מעודכנת", "admins")
        with self.assertRaises(ValueError):
            self.m.schedule(bid, time.time() - 10)
        self.m.schedule(bid, time.time() + 120)
        self.assertEqual(self.db.one("SELECT status FROM broadcasts WHERE id=?", (bid,))["status"], "scheduled")
        self.db.x("UPDATE broadcasts SET at=? WHERE id=?", (time.time() - 1, bid))

        async def go():
            n = await self.m.due_broadcasts()
            await asyncio.sleep(0.2)
            return n
        self.assertEqual(run(go()), 1)
        r = self.db.one("SELECT status, sent FROM broadcasts WHERE id=?", (bid,))
        self.assertEqual((r["status"], r["sent"]), ("done", 1))
        run(self.m.preview(1, "בדיקה"))
        self.assertIn("תצוגה מקדימה", self.hub.tg.sent[-1][1])
        bid2 = self.hub.admin.bc_create("למחיקה", "all")
        self.m.del_draft(bid2)
        self.assertIsNone(self.db.one("SELECT 1 FROM broadcasts WHERE id=?", (bid2,)))

    def test_purge_blocked(self):
        async def callfn(method, **p):
            if p.get("chat_id") == 6:
                raise TGError(method, "Forbidden: bot was blocked by the user", 403)
            return True
        self.hub.tg.call = callfn
        r = run(self.m.find_blocked())
        self.assertEqual(r["blocked"], 1)
        self.assertEqual(self.m.inactive_count(), 1)
        self.assertEqual(self.hub.admin.dashboard()["users"], 1)              # left the statistics
        self.hub.community.seen(6, {"first_name": "יוסי"})                    # writes again: back
        self.assertEqual(self.m.inactive_count(), 0)

    def test_jobs_board(self):
        from app.jobs import Job
        j = Job(7, "catalog", 1, "קטלוג")
        j.status = "running"
        self.hub.jobs.items[7] = j
        self.assertEqual(self.m.jobs()[0]["id"], 7)
        self.assertTrue(self.m.cancel_job(7))
        self.assertFalse(self.m.cancel_job(99))

    def test_catalog_diff_and_bulk_and_replace(self):
        a = movie(self.db, "סרט ישן")
        self.hub.movies.build()
        self.db.x("INSERT INTO files(file_unique_id,file_id,name,size,kind,chat_id,message_id,added) VALUES('u1','f1','Inception 2010 1080p.mkv',900000000,'video',1,1,?)",
                  (time.time(),))
        self.hub.movies.build()
        d = self.m.diffs()
        self.assertTrue(d and d[0]["added_n"] >= 1)
        b = movie(self.db, "סרט [HD] טוב")
        self.assertEqual(self.m.bulk([a, b], "hide", by=1), 2)
        self.assertEqual(self.db.one("SELECT hidden FROM movies WHERE id=?", (a,))["hidden"], 1)
        self.assertEqual(self.m.bulk([a], "genre_add", "28", by=1), 1)
        self.assertEqual(self.db.one("SELECT genre FROM movie_genres WHERE movie_id=?", (a,))["genre"], 28)
        with self.assertRaises(ValueError):
            self.m.bulk([a], "explode")
        r = self.m.find_replace("[HD]", "")
        self.assertEqual((r["count"], r["samples"][0]["new"], r["applied"]), (1, "סרט טוב", False))
        self.assertEqual(self.db.one("SELECT title FROM movies WHERE id=?", (b,))["title"], "סרט [HD] טוב")
        self.m.find_replace("[HD]", "", apply=True, by=1)
        self.assertEqual(self.db.one("SELECT title FROM movies WHERE id=?", (b,))["title"], "סרט טוב")

    def test_filters_notes_template_source(self):
        fid = self.m.save_filter("users", "VIP", {"q": "#VIP"})
        self.assertEqual(self.m.filters("users")[0]["params"], {"q": "#VIP"})
        self.m.del_filter(fid)
        self.assertEqual(self.m.filters("users"), [])
        with self.assertRaises(ValueError):
            self.m.save_filter("x", "a", {})
        self.m.add_note("שיפורים בחיפוש\nתיקון בנגן")
        n = self.m.latest_note()
        self.assertEqual(n["lines"], ["שיפורים בחיפוש", "תיקון בנגן"])
        self.m.set_template({"tags": ["חדשים"], "downloads": "5", "message": "ברוכים הבאים!"})
        said = []

        async def send(text, markup=None):
            said.append(text)
        run(self.hub.community.on_private(9, {"first_name": "חדש"}, "/start mv_12", send))
        self.assertEqual(self.m.tags(9), ["חדשים"])
        self.assertEqual(self.hub.admin.quota_override(9, "downloads"), 5)
        self.assertIn("ברוכים הבאים!", said)
        self.assertEqual(self.db.one("SELECT source FROM users WHERE id=9")["source"], "start:mv_12")
        self.assertIn("קישור משותף", self.m.source_label("start:mv_12"))

    def test_time_window(self):
        self.m.set_window("my_list", "0123456", 0, 1)          # open one minute a day: closed now (almost surely)
        from app.community import now_il
        d = now_il()
        closed = not (d.hour == 0 and d.minute == 0)
        self.assertEqual(self.m.window_closed(5, "my_list"), closed)
        self.assertFalse(self.m.window_closed(1, "my_list"))      # admins always
        if closed:
            self.assertFalse(self.hub.core.policy.effective(5, "my_list"))
        self.m.del_window("my_list")
        self.assertFalse(self.m.window_closed(5, "my_list"))
        with self.assertRaises(ValueError):
            self.m.set_window("nope_key", "1", 0, 60)

    def test_demo_and_id_search(self):
        self.assertFalse(self.m.demo_on(1))
        self.m.set_demo(1, True)
        out = self.m.demo(1, {"items": [{"id": 3, "title": "אמיתי", "poster": "http://x"}]})
        self.assertNotEqual(out["items"][0]["title"], "אמיתי")
        self.assertEqual(out["items"][0]["poster"], "")
        self.assertEqual(self.m.demo(5, {"id": 3, "title": "אמיתי"})["title"], "אמיתי")      # only the admin who turned it on
        self.db.x("INSERT INTO files(file_unique_id,file_id,name,size,kind,chat_id,message_id,added) VALUES('uq','FILEID123','a.mkv',1,'video',1,77,?)", (time.time(),))
        self.assertEqual(self.m.id_search("FILEID123")["files"][0]["message_id"], 77)
        self.assertIn("files", self.m.id_search("77"))
        with self.assertRaises(ValueError):
            self.m.id_search("ab")

    def test_link_scan(self):
        m = movie(self.db, "עם פוסטר")
        self.db.x("UPDATE movies SET poster='https://img/ok.jpg', backdrop='https://img/bad.jpg' WHERE id=?", (m,))

        class R:
            def __init__(self, c):
                self.status_code = c

        class C:
            async def head(self, u):
                return R(404 if "bad" in u else 200)

            async def get(self, u, headers=None):
                return R(404)
        r = run(self.m.link_scan(client=C()))
        self.assertEqual((r["total"], len(r["broken"]), r["broken"][0]["ref"]), (2, 1, m))
        self.assertEqual(self.m.link_state()["done"], 2)

    def test_log_quick_send_stats(self):
        import logging
        logging.getLogger("hub.t").warning("line for the file token=abc")
        txt = self.m.log_text()
        self.assertIn("line for the file", txt)
        self.assertNotIn("abc", txt.split("line for the file")[1].splitlines()[0])
        self.assertIn("נוקה", run(self.m.quick("cache", 1)))
        with self.assertRaises(ValueError):
            run(self.m.quick("boom", 1))
        self.m.send_stat(True)
        self.m.send_stat(False, TGError("copyMessage", "Bad Request: message to forward not found", 400))
        s = self.m.stats()["send_rate"]
        self.assertEqual((s["total"], s["ok"], s["rate"]), (2, 1, 50.0))
        self.assertEqual(s["reasons"][0]["reason"], "הקובץ נמחק מהקבוצה")

    def test_statistics(self):
        mid = movie(self.db, "להיט")
        now = time.time()
        for uid, ts in ((5, now - 3600), (6, now - 3 * 86400), (5, now - 10 * 86400)):
            self.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,ts) VALUES(?,?,0,0,0,?)", (uid, mid, ts))
        self.db.x("UPDATE users SET first_seen=?, last_seen=? WHERE id=5", (now - 40 * 86400, now))
        self.hub.admin.log_search(5, "אין כזה", 0)
        self.hub.admin.log_search(6, "אין כזה", 0)
        self.db.x("INSERT INTO movie_requests(user_id,query,ts) VALUES(5,'אין כזה',?)", (now,))
        st = self.m.stats()
        self.assertEqual(st["top_watched"]["week"][0]["c"], 2)
        self.assertEqual(st["top_watched"]["month"][0]["users"], 2)
        self.assertEqual(len(st["peak_hours"]), 24)
        self.assertEqual(st["retention"]["30"]["back"], 1)
        self.assertEqual(st["wanted"][0], {"q": "אין כזה", "searches": 2, "users": 2, "requests": 1})
        self.assertEqual(st["top_searches"][0]["zero"], 2)
        w = {x["label"]: x for x in st["weekly"]}
        self.assertEqual(w["🎬 כותרים שנשלחו"]["cur"], 2)
        self.assertEqual(w["🎬 כותרים שנשלחו"]["prev"], 1)
        self.assertIn("cost_per_user", st)
        data, name = self.m.monthly_csv()
        self.assertTrue(name.startswith("report-"))
        self.assertIn("להיט", data.decode("utf-8"))
        with self.assertRaises(ValueError):
            self.m.monthly_csv("2026/1")

    def test_catalog_send_records_failures(self):
        async def bad(source_id, uid):
            raise TGError("copyMessage", "Forbidden: bot was blocked by the user", 403)
        self.hub.movies._send = bad
        with self.assertRaises(TGError):
            run(self.hub.movies.send(1, 5))
        self.assertEqual(self.db.one("SELECT reason FROM send_stats")["reason"], "blocked")

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        owner = {"id": 1, "is_admin": True}
        st, o = call(app, "GET", "/api/admin/more", user=owner)
        self.assertEqual(st, 200)
        self.assertTrue(o["on"]["admin_todo_queue"])
        self.assertEqual(call(app, "GET", "/api/admin/home", user=owner)[0], 200)
        self.assertEqual(call(app, "POST", "/api/admin/users/5/tags", user=owner, body={"tags": ["VIP"]})[1]["tags"], ["VIP"])
        st, r = call(app, "GET", "/api/admin/insights", user=owner)
        self.assertIn("weekly", r)
        st, r = call(app, "GET", "/api/admin/insights/month.csv", user=owner)
        self.assertEqual(st, 200)
        st, r = call(app, "GET", "/api/admin/log.txt", user=owner)
        self.assertEqual(st, 200)
        self.assertEqual(call(app, "POST", "/api/admin/movies/replace", user=owner, body={"find": "x"})[0], 200)
        self.m.add_note("חדש!")
        st, r = call(app, "GET", "/api/public/changelog")
        self.assertEqual(r["lines"], ["חדש!"])
        # view_as_user: an admin reads as user 5, and cannot change anything
        u = self.hub.more.view_target(1, "5")
        self.assertEqual(u, 5)
        self.assertIsNone(self.hub.more.view_target(5, "6"))                  # not an admin
        self.hub.core.reg.set_many(["log_download"], "off", 1)
        self.assertEqual(call(app, "GET", "/api/admin/log.txt", user=owner)[0], 404)


if __name__ == "__main__":
    unittest.main()
