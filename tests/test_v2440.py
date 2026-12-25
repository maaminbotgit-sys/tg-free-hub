"""2.44.0: straight into the storage - the bot copies by itself from source groups it is in (the scan account adds it
where it may), and the scan account forwards straight into the storage at ⚡ too; and the catalog on the phone: kept
current every minute, the lists and the search answered there."""
import asyncio
import os
import shutil
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import vault as V  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests.test_v234 import TG, add_title, hub_with_vault  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


class MemberTG(TG):
    def __init__(self):
        super().__init__()
        self.in_groups: set[int] = set()
        self.fail_copy: set[int] = set()

    async def call(self, method, **p):
        if method == "getMe":
            return {"id": 111, "username": "hubbot", "is_bot": True}
        if method == "getChatMember":
            self.calls.append((method, p))
            if p["chat_id"] in self.in_groups:
                return {"status": "member"}
            raise TGError(method, "Bad Request: chat not found", 400)
        if method == "copyMessage" and p.get("from_chat_id") in self.fail_copy:
            self.calls.append((method, p))
            raise TGError(method, "Bad Request: chat not found", 400)
        return await super().call(method, **p)


class Base(unittest.TestCase):
    def setUp(self):
        self._gap = mock.patch.object(V, "SEND_GAP", 0)
        self._gap.start()
        self.addCleanup(self._gap.stop)
        self.hub = hub_with_vault()
        self.hub.tg = self.tg = MemberTG()
        self.db, self.vp = self.hub.db, self.hub.vault_posts
        self.hub.stickers.ensure = mock.AsyncMock(return_value={})
        self.bj = self.hub.botjoin


# ================================================================================================ the bot copies by itself
class DirectCopyTests(Base):
    def test_bot_in_the_group_copies_without_any_account(self):
        mid, sids = add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("UPDATE movie_sources SET file_row=0")                     # not in the bot's own library
        self.tg.in_groups.add(-1001)
        self.assertTrue(run(self.bj.check(-1001)))
        self.hub.movies.bridge_row = mock.AsyncMock(side_effect=AssertionError("no bridge"))
        n = run(self.vp.place_title("v", mid, bridge=True, bulk=False))
        self.assertEqual(n, 1)
        cp = [p for m, p in self.tg.calls if m == "copyMessage"]
        self.assertEqual((cp[0]["from_chat_id"], cp[0]["message_id"]), (-1001, mid * 100))
        self.assertIn("Film", cp[0]["caption"])                              # its own caption, in the same request

    def test_removed_from_the_group_goes_the_old_way(self):
        mid, sids = add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("UPDATE movie_sources SET file_row=0")
        self.tg.in_groups.add(-1001)
        run(self.bj.check(-1001))
        self.tg.fail_copy.add(-1001)
        run(self.vp.place_title("v", mid))
        self.assertFalse(self.bj.member(-1001))

    def test_scan_account_not_used_for_groups_the_bot_is_in(self):
        self.bj._set(-1001, True)
        vc = types.SimpleNamespace(can_forward_from=lambda c: True, was_missed=lambda s: False, fwd_left_today=lambda: 100)
        s = {"id": 1, "src": "grp", "file_row": 0, "chat_id": -1001, "msg_id": 5, "movie_id": 1}
        self.assertEqual(self.vp._bulk_run({"key": "v"}, [s], 0, 1, [{"id": 1}], "movie", "", vc), [])

    def test_titles_from_such_groups_are_copied_without_account_sends_left(self):
        mid, _ = add_title(self.db, "Film", "movie", ((0, 0),))
        self.db.x("UPDATE movie_sources SET file_row=0")
        self.bj._set(-1001, True)
        vc = self.hub.vault_copy
        with mock.patch.object(vc, "left_today", return_value=0), mock.patch.object(vc, "bulk_ok", return_value=False):
            run(vc.run_batch(limit=5))
        self.assertTrue(self.db.one("SELECT 1 FROM vp_files WHERE tkey='v' AND movie_id=?", (mid,)))


# ================================================================================================ joining
class JoinTests(Base):
    def acct(self, may=True, fail=None):
        su = self.hub.g2.scan_user
        ent = types.SimpleNamespace(megagroup=True, default_banned_rights=types.SimpleNamespace(invite_users=not may))
        calls = []

        class C:
            async def get_permissions(self, e, who):
                return types.SimpleNamespace(is_banned=False, has_left=False, is_admin=False, invite_users=False)

            async def get_input_entity(self, x):
                return ("bot", x)

            async def __call__(self, req):
                calls.append(req)
                if fail:
                    raise fail
                return True
        return su, ent, C(), calls

    def test_adds_the_bot_where_members_may_add(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        su, ent, c, calls = self.acct()

        async def after(req):
            calls.append(req)
            self.tg.in_groups.add(-1001)
            return True
        c.__class__.__call__ = lambda self_, req: after(req)
        with mock.patch.object(su, "configured", return_value=True), mock.patch.object(su, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(su, "peer", mock.AsyncMock(return_value=ent)), \
                mock.patch.object(self.bj, "_invite_request", side_effect=lambda ch, u: ("invite", ch, u)):
            r = run(self.bj.round())
        self.assertEqual(r["joined"], 1)
        self.assertEqual(calls[0][2], ("bot", "hubbot"))
        self.assertTrue(self.bj.member(-1001))

    def test_not_where_adding_is_not_allowed_and_not_again_soon(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        su, ent, c, calls = self.acct(may=False)
        with mock.patch.object(su, "configured", return_value=True), mock.patch.object(su, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(su, "peer", mock.AsyncMock(return_value=ent)):
            self.assertEqual(run(self.bj.round())["refused"], 1)
        self.assertEqual(calls, [])
        self.assertEqual(self.bj.waiting_groups(), [])                       # not tried again for 30 days

    def test_never_a_channel(self):
        su, ent, c, calls = self.acct()
        ch = type("Channel", (), {"megagroup": False})()
        self.assertFalse(run(self.bj.may_add(c, ch)))

    def test_restriction_stops_the_joining(self):
        add_title(self.db, "Film", "movie", ((0, 0),))
        su, ent, c, calls = self.acct(fail=type("PeerFloodError", (Exception,), {})("PEER_FLOOD"))
        with mock.patch.object(su, "configured", return_value=True), mock.patch.object(su, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(su, "peer", mock.AsyncMock(return_value=ent)), \
                mock.patch.object(self.bj, "_invite_request", side_effect=lambda ch, u: ("invite", ch, u)), \
                mock.patch("app.speed.is_restricted", return_value=True):
            run(self.bj.round())
        self.assertTrue(self.bj.stopped())

    def test_daily_limit(self):
        from app import features
        self.db.meta_set(f"botjoin:day:{features.today()}", "15")
        self.assertEqual(run(self.bj.round()), {"joined": 0, "member": 0, "refused": 0})


# ================================================================================================ ⚡ straight into the storage
class FastTests(Base):
    def test_scan_account_forwards_at_fast_too(self):
        sp = self.hub.speed
        sp.set_preset("fast")
        with mock.patch.object(self.hub.g2.scan_user, "configured", return_value=True):
            self.assertTrue(sp.bulk_forward_ok())
            sp.set_preset("slow")
            self.assertFalse(sp.bulk_forward_ok())

    def test_fast_is_gentler(self):
        sp = self.hub.speed
        sp.set_preset("fast")
        r = sp.ramp()
        self.assertLessEqual(r["batch"], 30)
        self.assertGreaterEqual(r["pause"], 30)


# ================================================================================================ the catalog on the phone
class PhoneCatalogTests(Base):
    def test_a_series_that_becomes_whole_reaches_the_phones_as_a_change(self):
        import json
        mid, _ = add_title(self.db, "Wolf", "series", ((1, 1), (1, 2)))
        self.db.x("INSERT OR REPLACE INTO movie_extra(movie_id,data,fetched) VALUES(?,?,?)",
                  (mid, json.dumps({"seasons": [{"n": 1, "episodes": 3}], "status": "Ended"}), time.time()))
        ep0 = self.hub.mindex.epoch()
        self.hub.seasons.refresh([mid])
        self.assertEqual(self.hub.mindex.epoch(), ep0)                       # no full download for everyone
        self.assertGreater(self.db.one("SELECT changed FROM movies WHERE id=?", (mid,))["changed"], time.time() - 60)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_phone_lists_without_the_server(self):
        script = r"""
global.window = global; global.document = { visibilityState: "visible", addEventListener() {} };
global.indexedDB = undefined;
require(process.argv[1]);
const items = [[1,"m","הסנדק","The Godfather",1972,9.2,[18],"",'1080p',100,1],
               [2,"s","דם זאב","Wolfblood",2012,7.1,[10751],"",'720p',300,40],
               [3,"m","התחלה","Inception",2010,8.8,[878,18],"",'1080p',200,2]];
const api = async () => ({ t: 1, epoch: "1.0", full: true, items, gone: [], genres: { 18: "דרמה", 878: "מדע בדיוני", 10751: "משפחה" } });
(async () => {
  await MovieIndex.sync(api);
  const out = {};
  out.all = MovieIndex.browse({ sort: "new" }).items.map((x) => x.id);
  out.drama = MovieIndex.browse({ genre: 18, sort: "rating" }).items.map((x) => x.id);
  out.series = MovieIndex.browse({ type: "series" }).items.map((x) => x.id);
  out.q = MovieIndex.browse({ q: "incep" }).items.map((x) => x.id);
  out.years = MovieIndex.browse({ year_from: 2000 }).total;
  out.page = MovieIndex.browse({}, 1, 1);
  out.group = MovieIndex.browse({ group: "-100123" });
  out.mylist = MovieIndex.browse({ mylist: true });
  out.emptyOk = MovieIndex.browse({ mylist: false, person: "" }) !== null;
  console.log(JSON.stringify(out));
})();
"""
        r = subprocess.run(["node", "-e", script, os.path.join(ROOT, "web", "core", "mindex.js")], capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        import json
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["all"], [2, 3, 1])                              # newest first
        self.assertEqual(out["drama"], [1, 3])                               # by rating
        self.assertEqual(out["series"], [2])
        self.assertEqual(out["q"], [3])
        self.assertEqual(out["years"], 2)
        self.assertEqual((len(out["page"]["items"]), out["page"]["more"], out["page"]["total"]), (1, True, 3))
        self.assertIsNone(out["group"])                                      # the server knows the groups
        self.assertIsNone(out["mylist"])
        self.assertTrue(out["emptyOk"])

    def test_app_uses_it(self):
        html = open(os.path.join(ROOT, "web", "movies.html"), encoding="utf-8").read()
        self.assertIn('fon("catalog_live")', html)
        self.assertIn("MovieIndex.browse(p0, offset, 30)", html)
        self.assertIn("MovieIndex.live(api)", html)

    def test_switches(self):
        from app import features, newdefaults
        self.assertEqual(newdefaults.V2440_NEW, ["scan_direct_fast", "bot_join_groups", "catalog_live"])
        for k in newdefaults.V2440_NEW:
            self.assertIn(k, features.LIVE)


if __name__ == "__main__":
    unittest.main()
