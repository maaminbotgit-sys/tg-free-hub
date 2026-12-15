"""Wave 9 part C (2.26.0): personal control, experiments, operations and the developer ecosystem."""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.registry import Viewer  # noqa: E402
from app.registry.layout import default_layout  # noqa: E402
from app.registry.store import RegistryError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave9c_keys.txt"), encoding="utf-8").read().split()
K1, K2 = "credits_footer", "public_status_page"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


def viewer(uid=5, admin=False, surface="mini"):
    return Viewer(surface, uid, admin, "", frozenset())


class AdvC(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.c = self.hub.advc
        self.reg = self.hub.core.reg
        self.reg.set_many(KEYS + [K1, K2], "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})

    def keys(self, v):
        return [e["key"] for e in self.hub.core.ui_manifest(v)["entries"]]

    def test_keys(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)
        from tests._tree import has, staged
        for f in ("web/features.html", "web/playground.html", "scripts/feat.py"):
            if f.startswith("scripts/") and staged() and not has(f):
                continue                                # an update from the bot before 2.29.0 had no scripts/
            self.assertTrue(os.path.exists(os.path.join(ROOT, f)), f)

    def test_own_toggles(self):
        pol = self.hub.core.policy
        pol.set(1, master="on", per_surface={"mini": "on"})
        self.assertEqual(pol.level_of(5, K1), "locked")
        self.c.set_user_toggle(K1, True)
        self.assertEqual(pol.level_of(5, K1), "hide")
        self.assertIn(K1, [i["key"] for i in pol.items_for(5, "mini")])
        pol.set_pref(5, K1, hidden=True, surface="mini")
        self.assertNotIn(K1, self.keys(viewer(5)))
        self.reg.set_state("adv_user_own_toggles", "off", 1, force=True)
        self.assertEqual(pol.level_of(5, K1), "locked")                  # off: back to the admin's levels

    def test_own_layout(self):
        L = self.hub.core.layouts
        L.publish("mini_home", L.save("mini_home", default_layout("mini_home"), 1)["version"], 1)
        with self.assertRaises(RegistryError):
            self.c.save_my_layout(5, "mini", {"settings": {"order": []}})          # locked until the admin opens it
        self.c.set_free_slots("mini_home", ["settings"])
        d = self.c.my_layout(5, "mini")
        items = d["slots"][0]["items"]
        self.assertTrue(any(i["key"] == K1 for i in items))
        order = [[i["key"], i["entry"]] for i in reversed(items)]
        self.c.save_my_layout(5, "mini", {"settings": {"order": order, "hidden": [[K1, "credits"]]}})
        m = self.hub.core.ui_manifest(viewer(5))
        refs = [(it["key"]) for s in m["layouts"]["mini_home"]["slots"] for it in s["items"]]
        self.assertNotIn(K1, refs)
        m6 = self.hub.core.ui_manifest(viewer(6))
        self.assertIn(K1, [it["key"] for s in m6["layouts"]["mini_home"]["slots"] for it in s["items"]])   # only mine

    def test_funnels(self):
        for uid in (5, 6, 7):
            self.c.step(uid, K1, "seen")
        self.c.step(5, K1, "tap")
        self.c.step(5, K1, "tap")                                         # once per user per day
        self.c.step(5, K1, "done")
        f = next(x for x in self.c.funnels() if x["key"] == K1)
        self.assertEqual((f["seen"], f["tap"], f["done"]), (3, 1, 1))
        self.assertEqual(f["tap_rate"], 0.33)

    def test_feedback(self):
        self.assertIn(K1, self.c.fresh())
        self.c.vote(5, K1, 1)
        self.c.vote(6, K1, -1)
        self.c.vote(5, K1, -1)                                            # a change of mind replaces the vote
        self.assertEqual(self.c.votes(K1), {"up": 0, "down": 2})
        m = self.hub.core.ui_manifest(viewer(5))
        self.assertTrue(any(x["key"] == K1 and x["voted"] == -1 for x in m["fresh"]))
        self.hub.db.x("UPDATE features SET updated_at=? WHERE key=?", (time.time() - 10 * 86400, K1))
        self.reg.reload()
        with self.assertRaises(RegistryError):
            self.c.vote(5, K1, 1)

    def test_beta_and_codes(self):
        self.c.set_audience(K1, "beta")
        self.assertNotIn(K1, self.keys(viewer(5)))
        self.hub.db.x("INSERT INTO user_tags(user_id,tag) VALUES(6,'beta')")
        self.assertIn(K1, self.keys(viewer(6)))
        self.c.set_audience(K1, "all")
        self.reg.set_state(K2, "off", 1, force=True)
        code = self.c.new_code(K2, uses=1)
        self.assertNotIn(K2, self.keys(viewer(5, surface="app")))
        r = self.c.redeem(5, code.lower())
        self.assertEqual(r["key"], K2)
        self.assertIn(K2, self.keys(viewer(5, surface="app")))
        with self.assertRaises(RegistryError):
            self.c.redeem(6, code)                                        # single use
        for _ in range(5):
            with self.assertRaises(RegistryError):
                self.c.redeem(7, "NOPE")
        with self.assertRaises(RegistryError) as e:
            self.c.redeem(7, code)
        self.assertIn("ניסיונות", str(e.exception))

    def test_sunset(self):
        self.hub.db.x("UPDATE features SET updated_at=? WHERE key=?", (time.time() - 70 * 86400, K1))
        self.reg.reload()
        self.assertIn(K1, [x["key"] for x in self.c.sunset()])
        self.assertTrue(self.c.sunset_report())
        self.assertIsNone(self.c.sunset_report())                         # weekly

    def test_change_windows(self):
        self.hub.s.admin_ids = {1, 9}
        self.hub.adv.set_critical(K1, True)
        self.c.set_windows([{"days": "", "start": "00:00", "end": "23:59"}])
        with self.assertRaises(RegistryError):
            self.reg.set_state(K1, "off", 9, force=True)
        self.reg.set_state(K1, "off", 1, force=True)                      # the main admin may
        self.reg.set_state(K2, "off", 9, force=True)                      # not critical: fine
        with self.assertRaises(RegistryError):
            self.c.set_windows([{"start": "25:00", "end": "10:00"}])

    def test_public_features(self):
        d = self.c.public_features()
        names = [i["name"] for g in d["groups"] for i in g["items"]]
        self.assertTrue(names)
        self.assertNotIn("key", json.dumps(d["groups"]))                  # no internal ids

    def test_rate_and_budget(self):
        self.c.add_rate(K1, 2)
        self.assertTrue(self.c.allow(K1, "u5"))
        self.assertTrue(self.c.allow(K1, "u5"))
        self.assertFalse(self.c.allow(K1, "u5"))
        self.assertTrue(self.c.allow(K1, "u6"))
        self.assertTrue(self.c.allow(K1, "u5", time.time() + 61))
        self.c.add_rate(K2, 10, "/api/public/status")
        self.assertEqual(self.c.path_feature("/api/public/status"), K2)
        with self.assertRaises(RegistryError):
            self.c.add_rate(K2, 10, "/etc")
        self.c.set_budget(K1, 50)
        for _ in range(6):
            r = self.c.measure(K1, 200)
        self.assertIsNone(r)                                              # warned once, then quiet for an hour
        self.assertTrue(any(p["key"] == K1 and p["p95"] == 200 for p in self.c.perf()))

    def test_api_keys_and_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        raw = self.c.new_key("ci", ["read", "toggle"], 2)
        H = {"x-api-key": raw}
        st, r = call(app, "GET", "/api/ext/features", headers=H)
        self.assertEqual(st, 200)
        self.assertTrue(r["items"])
        st, r = call(app, "POST", f"/api/ext/features/{K1}", headers=H, body={"state": "off"})
        self.assertEqual((st, r["state"]), (200, "off"))
        self.assertEqual(call(app, "GET", "/api/ext/features", headers=H)[0], 429)        # 2 a minute
        self.assertEqual(call(app, "GET", "/api/ext/layouts/app_home", headers=H)[0], 403)  # no layout scope
        self.assertEqual(call(app, "GET", "/api/ext/features", headers={"x-api-key": "bad"})[0], 403)
        adm = {"id": 1, "is_admin": True}
        self.assertEqual(call(app, "GET", "/api/admin/advc", user=adm)[0], 200)
        self.assertEqual(call(app, "GET", "/api/public/features")[0], 200)
        st, r = call(app, "GET", "/api/admin/advc/telemetry", user=adm)
        self.assertEqual(st, 200)
        self.assertNotIn('"user_id"', json.dumps(r))
        st, r = call(app, "POST", "/api/admin/advc/playground", user=adm, body={"states": {K1: "on"}})
        tok = r["token"]
        st, m = call(app, "GET", f"/api/admin/advc/playground/manifest?token={tok}&surface=mini", user=adm)
        self.assertEqual(st, 200)
        self.assertIn(K1, m["features"])
        self.assertEqual(self.reg.get(K1)["state"], "off")                # the preview changed nothing

    def test_preview_isolated(self):
        self.reg.set_state(K1, "off", 1, force=True)
        tok = self.c.preview({K1: "on"})
        m = self.c.preview_manifest(tok, viewer(1, True))
        self.assertIn(K1, m["features"])
        self.assertNotIn(K1, self.hub.core.ui_manifest(viewer(1, True))["features"])

    def test_git_sync(self):
        if not shutil.which("git"):
            self.skipTest("no git")
        d = tempfile.mkdtemp()
        os.environ["HUB_DATA"] = d
        try:
            r = self.c.git_sync("first")
            self.assertTrue(r["committed"])
            self.assertTrue(os.path.exists(os.path.join(d, "feature_config", "states.json")))
            self.assertFalse(self.c.git_sync("same")["committed"])         # nothing changed: no commit
            self.reg.set_state(K1, "off", 1, force=True)
            self.assertTrue(self.c.git_sync("changed")["committed"])
            self.assertEqual(len(self.c.git_log()), 2)
        finally:
            os.environ.pop("HUB_DATA", None)
            shutil.rmtree(d, ignore_errors=True)

    def test_cli(self):
        import subprocess
        from tests._tree import has
        if not has("scripts/feat.py"):
            self.skipTest("an update from the bot without scripts/")
        p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "feat.py"), "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("feat on", p.stdout)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "feat.py"), "list"], capture_output=True, text=True, timeout=30,
                           env={k: v for k, v in os.environ.items() if k not in ("HUB_URL", "HUB_KEY")})
        self.assertNotEqual(p.returncode, 0)

    def test_bot(self):
        from app.bot import Bot
        bot = Bot(self.hub)
        code = self.c.new_code(K2)
        run(bot.command(5, 5, f"/code {code}"))
        self.assertIn("נפתח", self.hub.tg.sent[-1][1])
        self.c.add_rate(K1, 1)
        run(bot.command(5, 5, "/about"))


if __name__ == "__main__":
    unittest.main()
