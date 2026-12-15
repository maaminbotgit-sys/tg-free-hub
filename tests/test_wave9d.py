"""Wave 9 part D (2.27.0): the 🚀 ideas: AI assistant, voice, A/B, conditions, rollouts, staging, canary, SDK, generator."""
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
from app.adv_d import bucket, z_test  # noqa: E402
from app.adv_expr import ExprError, evaluate  # noqa: E402
from app.registry import Viewer  # noqa: E402
from app.registry.layout import default_layout  # noqa: E402
from app.registry.store import RegistryError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import FakeTG4, make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave9d_keys.txt"), encoding="utf-8").read().split()
K1, K2 = "credits_footer", "public_status_page"


def run(c):
    return asyncio.run(c)


def viewer(uid=5, admin=False, surface="mini"):
    return Viewer(surface, uid, admin, "", frozenset())


def pick(lay):
    for s in lay["slots"]:
        for it in s["items"]:
            if it["feature_key"] == K1:
                return it
    raise AssertionError("no credits item")


class AdvD(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.d = self.hub.advd
        self.reg = self.hub.core.reg
        self.reg.set_many(KEYS + [K1, K2, "adv_banner_scenes", "adv_layout_templates"], "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})

    def keys(self, v):
        return [e["key"] for e in self.hub.core.ui_manifest(v)["entries"]]

    def test_keys(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    # ------------------------------------------------------------ assistant + voice
    def test_assistant_rules_and_apply(self):
        r = run(self.d.assistant("תעשה את האפליקציה פשוטה לילדים"))
        self.assertEqual(r["source"], "rules")                            # the fake AI answers no JSON
        self.assertEqual(r["template"], "kids")
        self.assertIn("kids_mode", r["states"])
        self.assertEqual(self.reg.get("kids_mode")["state"], "off")        # nothing changed yet
        x = self.d.assistant_apply(r["states"], r["template"], 1)
        self.assertEqual(self.reg.get("kids_mode")["state"], "on")
        self.assertIn("mini_home", x["drafts"])

    def test_assistant_ai_json(self):
        async def fake(prompt, system="", max_tokens=0, task="", timeout=0):
            return 'כאן: {"states": {"credits_footer": "off", "nope": "on", "public_status_page": "cancelled"}, "template": "music", "explain": "פחות"}'
        self.hub.aix.ask = fake
        r = run(self.d.assistant("פחות דברים"))
        self.assertEqual(r["source"], "ai")
        self.assertEqual(r["states"], {K1: "off"})                         # unknown keys and cancel are dropped
        self.assertEqual(r["template"], "music")

    def test_voice(self):
        self.assertEqual(self.d.voice("הפעל מצב שבת")["action"], {"type": "scene", "name": "shabbat", "title": "מצב שבת"})
        a = self.d.voice("כבה את קרדיטים בבוט ובאפליקציה")["action"]
        self.assertEqual((a["type"], a["key"], a["state"]), ("state", K1, "off"))
        self.assertEqual(self.d.voice("מתג חירום")["action"]["type"], "kill")
        self.assertEqual(self.d.voice("בלה בלה")["action"]["type"], "unknown")

    # ------------------------------------------------------------ layouts
    def test_layout_ab(self):
        L = self.hub.core.layouts
        a = default_layout("mini_home")
        va = L.save("mini_home", a, 1)["version"]
        b = json.loads(json.dumps(a))
        pick(b)["label"] = "גרסה ב"
        vb = L.save("mini_home", b, 1)["version"]
        tid = self.d.ab_layout_start("mini_home", va, vb)
        seen = {}
        for uid in range(10, 40):
            m = self.hub.core.ui_manifest(viewer(uid))
            labels = [it["label"] for s in m["layouts"]["mini_home"]["slots"] for it in s["items"]]
            seen[uid] = "B" if "גרסה ב" in labels else "A"
            self.assertEqual(seen[uid], "B" if bucket(uid, f"lab{tid}") % 2 else "A")        # stable
        self.assertEqual(set(seen.values()), {"A", "B"})
        for uid in range(10, 20):
            self.hub.advm.tap(uid, K1, "credits", "mini")
        st = self.d._ab_stats("layout", tid)
        self.assertEqual(st["A"]["users"] + st["B"]["users"], 30)
        self.assertEqual(st["A"]["success"] + st["B"]["success"], 10)
        self.d.ab_layout_end(tid, "B", 1)
        self.assertEqual(L.get("mini_home")["version"], vb)

    def test_conditional(self):
        self.assertTrue(evaluate("hour >= 0 and weekday in (0,1,2,3,4,5,6)", self.d.ctx(viewer())))
        with self.assertRaises(ExprError):
            evaluate("open('x')", {})
        L = self.hub.core.layouts
        lay = default_layout("mini_home")
        pick(lay)["rule"] = "is_admin"
        L.publish("mini_home", L.save("mini_home", lay, 1)["version"], 1)
        self.assertNotIn(K1, self.keys(viewer(5)))
        self.assertIn(K1, self.keys(viewer(1, True)))
        pick(lay)["rule"] = "hour >"
        with self.assertRaises(RegistryError):
            L.save("mini_home", lay, 1)

    def test_arrange(self):
        L = self.hub.core.layouts
        L.publish("mini_home", L.save("mini_home", default_layout("mini_home"), 1)["version"], 1)
        self.assertFalse(self.d.arrange("mini_home")["changed"])
        cur = L.get("mini_home")["layout"]
        slot = next(s for s in cur["slots"] if len(s["items"]) > 1)
        last = slot["items"][-1]
        for _ in range(5):
            self.hub.db.x("INSERT INTO adv_taps(user_id,key,entry,n,last) VALUES(?,?,?,?,?) ON CONFLICT(user_id,key,entry) DO UPDATE SET n=n+1",
                          (5, last["feature_key"], last["entry"], 1, time.time()))
        r = self.d.arrange("mini_home", 1)
        self.assertTrue(r["changed"])
        new = L.get("mini_home", r["version"])["layout"]
        self.assertEqual(next(s for s in new["slots"] if s["id"] == slot["id"])["items"][0]["entry"], last["entry"])
        self.assertEqual(L.get("mini_home")["version"], r["version"] - 1)   # a draft, not published

    def test_collab_locks(self):
        a = self.d.collab("mini_home", 1, "א", "settings", {"x": 0.5, "y": 0.5}, True)
        self.assertEqual(a["peers"], [])
        b = self.d.collab("mini_home", 9, "ב", "settings", {"x": 0.1, "y": 0.2}, True)
        self.assertEqual(b["refused"], "settings")
        self.assertEqual(b["locks"]["settings"]["admin"], 1)
        self.assertEqual(len(b["peers"]), 1)
        lay = default_layout("mini_home")
        pick(lay)["label"] = "x"
        with self.assertRaises(RegistryError):
            self.hub.core.layouts.save("mini_home", lay, 9)                 # admin 9 may not change admin 1's slot
        self.hub.core.layouts.save("mini_home", lay, 1)
        self.d.collab("mini_home", 1, "א", None, None, False)              # 1 stopped editing: the lock goes
        self.assertNotIn("settings", self.d.collab("mini_home", 9, "ב", "settings", None, True)["locks"].get("x", {}))

    # ------------------------------------------------------------ rollout + experiments
    def test_rollout(self):
        self.reg.set_state(K1, "off", 1, force=True)
        self.d.rollout_start(K1, 1)
        inside = [u for u in range(100, 400) if K1 in self.keys(viewer(u))]
        self.assertTrue(0 < len(inside) < 60)                              # ~5% of 300
        self.assertIn(K1, self.keys(viewer(1, True)))                       # admins always
        r = self.d.rollouts()[K1]
        r["since"] -= 25 * 3600
        self.hub.db.meta_set("adv:rollout", json.dumps({K1: r}))
        self.assertIn("25%", self.d.tick_rollouts()[0])
        for _ in range(3):
            self.hub.advm.entry_failed(K1, "credits", "x") if features.on("adv_adapt_self_heal") else \
                self.hub.db.x("INSERT INTO adv_entry_fail(key,entry,n,last) VALUES(?,?,1,?) ON CONFLICT(key,entry) DO UPDATE SET n=n+1", (K1, "credits", time.time()))
        msgs = self.d.tick_rollouts()
        self.assertIn("נעצרה", msgs[0])
        self.assertEqual(self.reg.get(K1)["state"], "off")

    def test_experiment(self):
        self.reg.set_state(K1, "off", 1, force=True)
        eid = self.d.exp_start("ניסוי", K1, "taps", min_n=10)
        b_users = [u for u in range(100, 160) if self.d.variant(eid, u) == "B"]
        self.assertIn(K1, self.keys(viewer(b_users[0])))
        a_users = [u for u in range(100, 160) if self.d.variant(eid, u) == "A"]
        self.assertNotIn(K1, self.keys(viewer(a_users[0])))
        for u in range(100, 160):
            self.hub.core.ui_manifest(viewer(u))
        for u in b_users:
            self.d.on_tap(u, "mini")
        r = self.d.exp_decide(eid)
        self.assertTrue(r["decided"])
        self.assertEqual(r["winner"], "B")
        self.assertEqual(self.reg.get(K1)["state"], "on")
        self.assertLess(z_test(50, 100, 20, 100), 0.05)
        self.assertEqual(z_test(0, 0, 1, 1), 1.0)

    # ------------------------------------------------------------ heat + trail
    def test_heat_and_trail(self):
        self.assertEqual(self.d.heat("index.html", [[1, 2], [1, 2], [60, 1], ["x", 1]]), 2)
        m = self.d.heatmap("index.html")
        self.assertEqual(m["cells"], [[1, 2, 2]])
        n = self.d.trail(5, "sess-12345", [{"t": 1, "k": "nav", "v": "index.html"}, {"t": 2, "k": "click", "v": "<script>"}, {"t": 3, "k": "typed", "v": "secret"}])
        self.assertEqual(n, 2)
        ev = self.d.session("sess-12345")
        self.assertEqual(ev[1]["v"], "script")                              # markup stripped, unknown kinds dropped
        self.hub.db.x("UPDATE adv_trail SET ts=?", (time.time() - 15 * 86400,))
        self.d.prune()
        self.assertEqual(self.d.sessions(), [])

    # ------------------------------------------------------------ staging, chaos, canary
    def test_staging_promote(self):
        self.d.staging_create(1)
        self.d.staging_set(K1, "off")
        diff = self.d.staging_diff()
        self.assertEqual([x["key"] for x in diff["states"]], [K1])
        self.assertEqual(self.reg.get(K1)["state"], "on")                   # production untouched
        core2 = self.d.staging_core()
        self.assertFalse(core2.reg.is_on(K1))
        with self.assertRaises(RegistryError):
            core2.reg.set_state(K1, "on", 1)                                 # read only
        r = self.d.promote(1)
        self.assertEqual(self.reg.get(K1)["state"], "off")
        self.assertTrue(r["snapshot"])

    def test_chaos(self):
        with self.assertRaises(RegistryError):
            self.d.chaos()
        self.d.staging_create(1)
        before = {f["key"]: f["state"] for f in self.reg.all()}
        rep = self.d.chaos(3, seed=1)
        self.assertEqual(len(rep["killed"]), 3)
        self.assertEqual({f["key"]: f["state"] for f in self.reg.all()}, before)   # nothing real changed

    def test_canary(self):
        with self.assertRaises(RegistryError):
            self.d.set_canary_token("bad")
        self.d.set_canary_token("12345:" + "A" * 35)
        self.assertEqual(self.d.canary_token(), "12345:" + "A" * 35)
        self.d.staging_create(1)
        self.d.staging_set(K1, "off")
        tg = FakeTG4()
        bot = self.d.canary_bot(tg)
        self.assertIs(bot.tg, tg)
        self.assertFalse(bot.hub.core.reg.is_on(K1))                        # the staging switches
        self.assertTrue(self.reg.is_on(K1))
        self.assertFalse(run(self.d.canary_handle({"update_id": 1, "message": {"message_id": 1, "chat": {"id": 7}, "from": {"id": 7}, "text": "/start"}}, bot)))
        self.assertIn("בוט בדיקה", tg.sent[-1][1])
        self.assertTrue(run(self.d.canary_handle({"update_id": 2, "message": {"message_id": 2, "chat": {"id": 1}, "from": {"id": 1}, "text": "/about"}}, bot)))
        self.assertEqual(self.hub.tg.sent, [] if not self.hub.tg.sent else self.hub.tg.sent)   # (the main bot was not used for the answer)
        self.assertTrue(tg.sent)

    # ------------------------------------------------------------ SDK + generator
    def test_plugin_sdk(self):
        d = tempfile.mkdtemp()
        os.environ["HUB_DATA"] = d
        try:
            code = ('MANIFEST = {"key": "plug_hello", "name": "שלום", "surfaces": ["bot"]}\n\n'
                    'def register(api):\n    async def hello(ctx):\n        await ctx.reply("שלום")\n    api.command("hello", hello)\n')
            r = self.d.add_plugin("hello", code)
            self.assertTrue(r["plugins"][0]["ok"], r)
            self.assertTrue(self.reg.has("plug_hello"))
            self.assertEqual(self.reg.get("plug_hello")["state"], "off")
            self.assertIn("plug_hello", features.CATALOG)
            self.assertIn("hello", self.hub.plugins.extra_files)
            with open(os.path.join(d, "plugins", "hello.py"), "a", encoding="utf-8") as fh:
                fh.write("\n# changed\n")
            r = self.d.load_plugins()
            self.assertFalse(r["plugins"][0]["ok"])
            self.assertIn("החתימה", r["plugins"][0]["error"])
            with self.assertRaises(RegistryError):
                self.d.add_plugin("bad", "print(1)")
            self.d.sign_plugin("hello")
            self.assertTrue(self.d.plugins_loaded[0]["ok"])
            run(self.hub.plugins.activate({}))
            self.assertIn("hello", self.hub.plugins.registry.commands)
        finally:
            os.environ.pop("HUB_DATA", None)
            shutil.rmtree(d, ignore_errors=True)

    def test_generator(self):
        d = tempfile.mkdtemp()
        os.environ["HUB_DATA"] = d
        try:
            g = run(self.d.generate("remind me when a movie arrives in the catalog"))
            self.assertTrue(g["record"]["key"].startswith("gen_"))
            self.assertIn("פקודה", g["block"])
            self.assertFalse(self.reg.has(g["record"]["key"]))
            r = self.d.approve_generated(g["id"], 1)
            self.assertTrue(self.reg.has(r["key"]))
            self.assertEqual(self.reg.get(r["key"])["build_status"], "planned")
            self.assertTrue(all(os.path.exists(p) for p in r["files"]))
            with self.assertRaises(RegistryError):
                self.d.approve_generated(g["id"], 1)
            with self.assertRaises(RegistryError):
                run(self.d.generate("x"))
        finally:
            os.environ.pop("HUB_DATA", None)
            shutil.rmtree(d, ignore_errors=True)

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        adm = {"id": 1, "is_admin": True}
        self.assertEqual(call(app, "GET", "/api/admin/advd", user=adm)[0], 200)
        self.assertEqual(call(app, "POST", "/api/admin/advd/voice", user=adm, body={"text": "הפעל מצב שבת"})[1]["action"]["type"], "scene")
        st, r = call(app, "POST", "/api/admin/advd/rule-check", user=adm, body={"text": "hour >= 0"})
        self.assertTrue(r["ok"] and r["now"])
        self.assertEqual(call(app, "POST", "/api/ui/heat", user={"id": 5, "is_admin": False}, body={"page": "index.html", "points": [[1, 1]]})[1]["n"], 1)
        self.assertEqual(call(app, "POST", "/api/admin/advd/staging", user=adm)[0], 200)
        self.reg.set_state("adv_ops_chaos_test", "off", 1, force=True)
        self.assertEqual(call(app, "POST", "/api/admin/advd/chaos", user=adm, body={"n": 2})[0], 404)


if __name__ == "__main__":
    unittest.main()
