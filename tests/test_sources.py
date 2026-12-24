"""2.30.0: content_sources (the groups picker), the new defaults (newdefaults) and the ✨ quick switches."""
import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub  # noqa: E402
from tests import _httpx_stub  # noqa: E402,F401

from app import features, newdefaults  # noqa: E402
from app.sources import SourcesError  # noqa: E402
from tests.test_features import make_hub  # noqa: E402


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


class FakeJob:
    def __init__(self, i):
        self.id = i


def add_group(db, cid, title, total=10):
    db.conn.execute("INSERT OR REPLACE INTO tg_groups(chat_id, title, total, complete, synced_at) VALUES(?,?,?,1,?)",
                    (cid, title, total, time.time()))
    db.conn.commit()


def add_movie(db, title, chat_id, msg_id=1):
    cur = db.conn.execute("INSERT INTO movies(key, title, n_sources) VALUES(?,?,1)", ("movie:" + title, title))
    mid = cur.lastrowid
    db.conn.execute("INSERT INTO movie_sources(movie_id, ref, src, chat_id, msg_id) VALUES(?,?,?,?,?)",
                    (mid, f"g:{chat_id}:{msg_id}", "grp", chat_id, msg_id))
    db.conn.commit()
    return mid


class SourcesTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.s = self.hub.sources
        self.calls = []
        tgu = self.hub.tguser
        tgu.configured = lambda: True

        async def list_groups(limit=60, scan=300):
            return [{"id": -1001, "title": "סרטים HD", "channel": True, "username": "films_hd", "members": 5000},
                    {"id": -1002, "title": "שירים ישראליים", "channel": False, "username": "", "members": 40},
                    {"id": -1003, "title": "סתם קבוצה", "channel": False, "username": "", "members": 3}]
        tgu.list_groups = list_groups
        self.hub.jobs.start_sync = lambda uid, ref: (self.calls.append(("sync", ref)), FakeJob(7))[1]
        self.hub.jobs.start_media_scan = lambda uid, cid, title="": (self.calls.append(("scan", cid)), FakeJob(7))[1]
        self.hub.jobs.start_music_import = lambda uid, cid: (self.calls.append(("music", cid)), FakeJob(8))[1]

    def test_state_lists_and_filters(self):
        add_group(self.hub.db, -1001, "סרטים HD")
        st = run(self.s.state())
        ids = [g["id"] for g in st["groups"]]
        self.assertEqual(ids[0], -1001)                         # sources first
        self.assertEqual(st["totals"]["all"], 3)
        self.assertEqual(st["totals"]["movies"], 1)
        g = st["groups"][0]
        self.assertTrue(g["movies"] and g["read"] and g["channel"])
        self.assertEqual(g["username"], "films_hd")
        self.assertEqual([g["id"] for g in run(self.s.state(q="שירים"))["groups"]], [-1002])
        self.assertEqual([g["id"] for g in run(self.s.state(q="@films"))["groups"]], [-1001])
        self.assertEqual([g["id"] for g in run(self.s.state(kind="movies"))["groups"]], [-1001])
        self.assertEqual({g["id"] for g in run(self.s.state(kind="groups"))["groups"]}, {-1002, -1003})

    def test_lite_skips_telegram(self):
        async def boom(**k):
            raise AssertionError("lite must not ask Telegram")
        self.hub.tguser.list_groups = boom
        add_group(self.hub.db, -1001, "סרטים HD")
        st = run(self.s.state(lite=True))
        self.assertEqual(st["totals"]["movies"], 1)

    def test_dialog_error_is_shown(self):
        async def down(**k):
            raise RuntimeError("network")
        self.hub.tguser.list_groups = down
        st = run(self.s.state())
        self.assertIn("לא הצלחתי", st["error"])

    def test_movies_off_hides_and_on_comes_back(self):
        db = self.hub.db
        add_group(db, -1001, "סרטים HD")
        add_group(db, -1002, "אחר")
        only = add_movie(db, "רק משם", -1001, 1)
        both = add_movie(db, "משניהם", -1001, 2)
        db.conn.execute("INSERT INTO movie_sources(movie_id, ref, src, chat_id, msg_id) VALUES(?,?,?,?,?)",
                        (both, "g:-1002:5", "grp", -1002, 5))
        db.conn.commit()
        r = run(self.s.set_movies(1, -1001, False))
        self.assertEqual(r["removed"], 1)
        self.assertIn(-1001, self.s.movies_off())
        self.assertEqual(db.one("SELECT hidden FROM movies WHERE id=?", (only,))["hidden"], 2)
        self.assertEqual(db.one("SELECT hidden FROM movies WHERE id=?", (both,))["hidden"], 0)
        st = run(self.s.state())
        self.assertFalse(next(g for g in st["groups"] if g["id"] == -1001)["movies"])
        # on again: no longer off, a sync starts
        self.s._rebuild = lambda: asyncio.sleep(0)
        r = run(self.s.set_movies(1, -1001, True))
        self.assertNotIn(-1001, self.s.movies_off())
        self.assertIn(("scan", -1001), self.calls)            # 2.31.0: only the files of the group, not all its history
        self.assertIn("חזרה", r["text"])

    def test_new_group_starts_sync(self):
        r = run(self.s.set_movies(1, -1003, True))
        self.assertEqual(self.calls, [("scan", -1003)])
        self.assertEqual(r["job"], 7)

    def test_music_needs_store_then_on_and_off(self):
        ms = self.hub.music
        ms.store = lambda: None
        with self.assertRaises(SourcesError):
            run(self.s.set_music(1, -1002, True))
        ms.store = lambda: {"chat_id": -100}
        run(self.s.set_music(1, -1002, True))
        self.assertIn(-1002, ms.music_groups())
        self.assertIn(("music", -1002), self.calls)
        db = self.hub.db
        for i, fid in ((1, ""), (2, ""), (3, "AgADkept")):
            db.conn.execute("INSERT INTO music_tracks(title, src, file_id, added) VALUES(?,?,?,?)",
                            (f"שיר {i}", f"grp:-1002:{i}", fid, time.time()))
        db.conn.commit()
        self.hub.admin.delete_song = lambda tid: db.conn.execute("DELETE FROM music_tracks WHERE id=?", (tid,))
        r = run(self.s.set_music(1, -1002, False))
        self.assertEqual(r["removed"], 2)
        self.assertNotIn(-1002, ms.music_groups())
        self.assertEqual(db.one("SELECT COUNT(*) n FROM music_tracks")["n"], 1)

    def test_feature_off_refuses(self):
        self.hub.core.reg.set_state("content_sources", "off", 1)
        try:
            with self.assertRaises(SourcesError):
                run(self.s.state())
        finally:
            self.hub.core.reg.set_state("content_sources", "on", 1)

    def test_catalog_skips_off_groups(self):
        self.s._set_off(-1001, True)
        self.assertEqual(self.s.movies_off(), {-1001})
        self.s._set_off(-1001, False)
        self.assertEqual(self.s.movies_off(), set())


class BotScreensTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.sent = []
        from app.admin_ui import AdminUI

        class Bot:
            async def _send(s, chat, text, **kw):
                self.sent.append((text, kw.get("reply_markup")))
        self.ui = AdminUI(self.hub, Bot())

    def buttons(self):
        return [b["callback_data"] for row in (self.sent[-1][1] or {}).get("inline_keyboard", []) for b in row]

    def test_new_groups_and_toggle(self):
        run(self.ui.on_callback(1, 1, "ad:new"))
        self.assertIn("ad:new:recent", self.buttons())
        run(self.ui.on_callback(1, 1, "ad:new:recent"))
        b = [x for x in self.buttons() if x.startswith("ad:newt:recent:0:panel_prev_next")]
        self.assertTrue(b)
        reg = self.hub.core.reg
        before = reg.get("panel_prev_next")["state"]
        msg = run(self.ui.on_callback(1, 1, b[0]))
        self.assertNotEqual(reg.get("panel_prev_next")["state"], before)
        self.assertIn(msg, ("הופעל", "כובה"))
        self.assertTrue(all(len(x.encode()) <= 64 for x in self.buttons()))

    def test_new_all_on_skips_keep_off(self):
        reg = self.hub.core.reg
        run(self.ui.on_callback(1, 1, "ad:newa:w9:0"))
        self.assertTrue(all(reg.get(k)["state"] != "on" for k in newdefaults.W9 if reg.has(k)))
        run(self.ui.on_callback(1, 1, "ad:newa:w9:1"))
        for k in newdefaults.W9:
            if reg.has(k):
                self.assertEqual(reg.get(k)["state"] == "on", k not in newdefaults.KEEP_OFF, k)

    def test_sources_screen_needs_account(self):
        self.hub.tguser.configured = lambda: False
        run(self.ui.on_callback(1, 1, "ad:src"))
        self.assertTrue(self.sent)


class NewDefaultsTests(unittest.TestCase):
    def test_lists(self):
        self.assertFalse(set(newdefaults.NEW_ON) & set(newdefaults.KEEP_OFF))
        self.assertTrue(set(newdefaults.NEW_ON) <= features.DEFAULT_ON)
        self.assertIn("content_sources", newdefaults.NEW_ON)

    def test_apply_once_and_respects_admin(self):
        hub = make_hub()
        reg, db = hub.core.reg, hub.db
        k1, k2 = [k for k in newdefaults.NEW_ON if reg.has(k) and k != "adv_adapt_whatsnew_gen"][:2]
        db.meta_set(newdefaults.MARK, "")
        reg.set_state(k1, "off", 1)                      # the admin switched it off by hand
        reg.set_many([k2], "off", 0, force=True)          # off by the system (an old install)
        out = newdefaults.apply(hub)
        self.assertEqual(reg.get(k1)["state"], "off")
        self.assertEqual(reg.get(k2)["state"], "on")
        self.assertIn(k2, out["on"])
        reg.set_many([k2], "off", 0, force=True)
        self.assertEqual(newdefaults.apply(hub), {"on": []})   # once only
        self.assertEqual(reg.get(k2)["state"], "off")

    def test_quick(self):
        hub = make_hub()
        q = newdefaults.quick(hub)
        self.assertEqual([g["id"] for g in q["groups"]], ["v240", "v239", "v235", "v234", "v233", "v232", "v231", "v231s", "recent", "w10", "w9"])
        items = {i["key"]: i for g in q["groups"] for i in g["items"]}
        self.assertEqual(items["apk_shrink"]["state"], "off")
        self.assertTrue(items["apk_shrink"]["off_reason"])
        self.assertEqual(items["content_sources"]["state"], "on")
        self.assertIn("native_changed", q)


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _fastapi_stub.install()
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            raise unittest.SkipTest("real FastAPI installed: covered by the app itself")

    def setUp(self):
        from app.main import create_app
        from tests.test_core_api import ADMIN, call
        self.call, self.admin = call, ADMIN
        self.hub = make_hub()
        self.hub.tguser.configured = lambda: False
        self.app = create_app(self.hub.s)
        self.app.state.hub = self.hub

    def req(self, method, url, body=None):
        return self.call(self.app, method, url, user=self.admin, body=body)

    def test_sources_routes(self):
        st, res = self.req("GET", "/api/admin/sources?lite=1")
        self.assertEqual(st, 200)
        self.assertIn("totals", res)
        self.hub.jobs.start_sync = lambda uid, ref: FakeJob(3)
        self.hub.jobs.start_media_scan = lambda uid, cid, title="": FakeJob(3)
        st, res = self.req("POST", "/api/admin/sources/-1005", body={"movies": True})
        self.assertEqual(st, 200)
        self.assertEqual(res["movies"]["job"], 3)
        self.hub.music.store = lambda: None
        st, res = self.req("POST", "/api/admin/sources/-1005", body={"music": True})
        self.assertEqual(st, 400)
        self.hub.core.reg.set_state("content_sources", "off", 1)
        st, res = self.req("GET", "/api/admin/sources")
        self.assertEqual(st, 404)

    def test_quick_route(self):
        st, res = self.req("GET", "/api/admin/quick-features")
        self.assertEqual(st, 200)
        self.assertEqual(len(res["groups"]), 11)


if __name__ == "__main__":
    unittest.main()
