"""Wave 9 part B (2.25.0): the regular extensions of the banner, layouts, states and the surface adapter."""
import asyncio
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.adv_more import _merge, contrast, fit_color, gesture_problems  # noqa: E402
from app.registry import Viewer  # noqa: E402
from app.registry.layout import default_layout, validate  # noqa: E402
from app.registry.store import RegistryError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave9b_keys.txt"), encoding="utf-8").read().split()
K1, K2 = "credits_footer", "public_status_page"


def run(c):
    return asyncio.run(c)


def pick(lay):
    for s in lay["slots"]:
        for it in s["items"]:
            if it["feature_key"] == K1:
                return s, it
    raise AssertionError("no credits item")


def viewer(uid=5, admin=False, surface="mini", **kw):
    v = Viewer(surface, uid, admin, "", frozenset())
    for k, x in kw.items():
        setattr(v, k, x)
    return v


class AdvB(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.m = self.hub.advm
        self.reg = self.hub.core.reg
        self.reg.set_many(KEYS + [K1, K2], "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})

    def keys(self, v):
        return [e["key"] for e in self.hub.core.ui_manifest(v)["entries"]]

    def test_live_keys(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)

    # ------------------------------------------------------------ banner
    def test_live_viewers(self):
        self.m.seen("mini", 5)
        self.m.seen("bot", 5)
        self.m.seen("app", 7)
        n = self.m.live_now()
        self.assertEqual((n["mini"], n["bot"], n["app"], n["total"]), (1, 1, 1, 2))
        self.m.live["app"][7] = time.time() - 120
        self.assertEqual(self.m.live_now()["app"], 0)

    def test_tips(self):
        f = self.reg.get(K1)
        self.hub.db.x("UPDATE features SET updated_at=? WHERE key=?", (time.time() - 40 * 86400, K1))
        f["updated_at"] = time.time() - 40 * 86400
        tips = self.m.tips(force=True)
        t = next(t for t in tips if t["key"] == K1)
        self.assertEqual(t["action"], "off")
        self.m.tip_done(t["id"], 1)
        self.assertEqual(self.reg.get(K1)["state"], "off")
        self.assertFalse(any(x["id"] == t["id"] for x in self.m.tips()))

    def test_widgets_and_my_banner(self):
        w = self.m.widgets(1)
        self.assertEqual({x["id"] for x in w["items"]}, {"users_now", "users_today", "errors", "ai_cost", "jobs", "disk"})
        lay = default_layout("admin_banner")
        slot = next(s for s in lay["slots"] if s["items"])
        slot["items"] = [it for it in slot["items"] if it["entry"] in ("errors", "jobs")]
        self.m.save_my_banner(1, lay)
        self.assertEqual([x["id"] for x in self.m.widgets(1)["items"]], ["errors", "jobs"])
        self.assertEqual(len(self.m.widgets(2)["items"]), 6)               # another admin: the shared banner
        self.m.save_my_banner(1, None)
        self.assertEqual(len(self.m.widgets(1)["items"]), 6)

    # ------------------------------------------------------------ layouts
    def test_layout_schedule(self):
        L = self.hub.core.layouts
        a = default_layout("mini_home")
        L.publish("mini_home", L.save("mini_home", a, 1)["version"], 1)
        b = json.loads(json.dumps(a))
        s, it = pick(b)
        it["label"] = "ערב"
        vb = L.save("mini_home", b, 1)["version"]
        rid = self.m.add_rule("mini_home", vb, "תמיד", days="0123456", start="00:00", end="23:59")
        v = viewer()
        m = self.hub.core.ui_manifest(v)
        labels = [it["label"] for sl in m["layouts"]["mini_home"]["slots"] for it in sl["items"]]
        self.assertIn("ערב", labels)
        e1 = self.hub.core.etag(v)
        self.m.del_rule(rid)
        self.assertNotEqual(self.hub.core.etag(v), e1)                    # the ETag follows the schedule
        with self.assertRaises(RegistryError):
            self.m.add_rule("mini_home", 99, days="1")

    def test_layers_role_tag_device(self):
        base = default_layout("mini_home")
        lay = json.loads(json.dumps(base))
        s, it = pick(lay)
        it["label"] = "לטאבלט"
        self.m.save_variant("mini_home", "device:tablet", {"slots": [s]}, 1)
        m = self.hub.core.ui_manifest(viewer(device="tablet"))
        self.assertIn("לטאבלט", [it["label"] for sl in m["layouts"]["mini_home"]["slots"] for it in sl["items"]])
        m = self.hub.core.ui_manifest(viewer(device="phone"))
        self.assertNotIn("לטאבלט", [it["label"] for sl in m["layouts"]["mini_home"]["slots"] for it in sl["items"]])
        s2 = json.loads(json.dumps(s))
        next(i for i in s2["items"] if i["feature_key"] == K1)["label"] = "לילדים"
        self.hub.db.x("INSERT INTO user_tags(user_id,tag) VALUES(5,'kids')")
        self.m.save_variant("mini_home", "tag:kids", {"slots": [s2]}, 1)
        m = self.hub.core.ui_manifest(viewer(device="tablet"))
        self.assertIn("לילדים", [it["label"] for sl in m["layouts"]["mini_home"]["slots"] for it in sl["items"]])   # the tag wins
        with self.assertRaises(RegistryError):
            self.m.save_variant("mini_home", "device:tv", base)
        self.assertEqual(_merge({"slots": [{"id": "a", "items": [1]}, {"id": "new", "items": []}]}, {"slots": [{"id": "b", "items": [2]}]})["slots"][1]["id"], "b")

    def test_copy_between(self):
        r = self.m.copy_layout("mini_home", "app_home", 1)
        self.assertTrue(r["moved"])
        self.assertFalse(r["published"])
        self.assertEqual(validate("app_home", self.hub.core.layouts.get("app_home", r["version"])["layout"]), [])
        r = self.m.copy_layout("app_home", "bot_menu", 1)
        self.assertTrue(r["skipped"])                                     # rows have no command in the bot

    def test_gestures(self):
        e, w = gesture_problems("mini_home", {"gestures": {"swipe_down": "open"}})
        self.assertTrue(e)
        e, w = gesture_problems("app_home", {"gestures": {"swipe_right": "share", "double": "copy"}})
        self.assertFalse(e)
        self.assertTrue(w)
        lay = default_layout("mini_home")
        s, it = pick(lay)
        it["gestures"] = {"double": "share"}
        L = self.hub.core.layouts
        L.publish("mini_home", L.save("mini_home", lay, 1)["version"], 1)
        m = self.hub.core.ui_manifest(viewer())
        self.assertTrue(any(e.get("gestures") == {"double": "share"} for e in m["entries"]))
        it["gestures"] = {"swipe_down": "open"}
        with self.assertRaises(RegistryError):
            L.save("mini_home", lay, 1)

    def test_widget_sizes(self):
        lay = default_layout("mini_home")
        s = next(x for x in lay["slots"] if x["items"])
        s["items"][0]["size"] = "2x2"
        self.assertEqual(validate("mini_home", lay), [])
        self.reg.set_state("adv_layout_widgets_home", "off", 1, force=True)
        self.assertTrue(validate("mini_home", lay))

    # ------------------------------------------------------------ states
    def test_per_user_override(self):
        self.reg.set_state(K1, "off", 1, force=True)
        self.m.set_override(K1, "u:5", "on", 1)
        self.assertIn(K1, self.keys(viewer(5)))
        self.assertNotIn(K1, self.keys(viewer(6)))
        self.hub.db.x("INSERT INTO user_tags(user_id,tag) VALUES(6,'vip')")
        self.m.set_override(K1, "t:vip", "on", 1)
        self.assertIn(K1, self.keys(viewer(6)))
        self.reg.set_state(K1, "on", 1, force=True)
        self.m.set_override(K1, "r:user", "off", 1)
        self.assertNotIn(K1, self.keys(viewer(7)))
        with self.assertRaises(RegistryError):
            self.m.set_override(K1, "x:1", "on")

    def test_expire(self):
        self.reg.set_state(K1, "off", 1, force=True)
        r = self.m.set_temp(K1, "on", 48, 1)
        self.assertEqual(self.reg.get(K1)["state"], "on")
        self.assertEqual(r["revert_to"], "off")
        self.assertEqual(self.m.tick_expire(), [])
        self.assertEqual(self.m.tick_expire(time.time() + 49 * 3600), [(K1, "off")])
        self.assertEqual(self.reg.get(K1)["state"], "off")

    def test_graph_and_costs(self):
        g = self.m.graph()
        self.assertIn("nodes", g)
        self.assertTrue(all(e["from"] in {n["id"] for n in g["nodes"]} for e in g["edges"]))
        self.assertIn("ai", self.m.cost_hints("ai_streaming_reply"))
        self.assertIn("tg", self.m.cost_hints("weekly_digest"))
        self.m.used(K1, 4)
        self.assertEqual(self.m.costs()["items"].get(K1, {"uses_30d": 4})["uses_30d"], 4)

    def test_approval(self):
        self.hub.s.admin_ids = {1, 9}
        self.hub.adv.set_critical(K1, True)
        with self.assertRaises(RegistryError):
            self.reg.set_state(K1, "off", 1, force=True)
        self.assertEqual(self.reg.get(K1)["state"], "on")
        a = [x for x in self.m.approvals() if x["status"] == "pending"][0]
        with self.assertRaises(RegistryError):
            self.m.decide(a["id"], 1, True)                                # not the same admin
        self.m.decide(a["id"], 9, True)
        self.assertEqual(self.reg.get(K1)["state"], "off")
        self.reg.set_state(K1, "on", 0, force=True)                       # the system (schedules, …) is not stopped

    def test_webhooks(self):
        got = []

        async def fake(url, body, headers):
            got.append((url, json.loads(body), headers))
            return 200
        self.m.post_fn = fake
        w = self.m.add_webhook("https://x.co/h", kinds="state")
        with self.assertRaises(RegistryError):
            self.m.add_webhook("http://insecure")
        n = run(self.m.deliver({"event": "state", "keys": [K1], "ts": 1, "rev": 1, "states": {K1: "off"}}))
        self.assertEqual(n, 1)
        url, body, hd = got[0]
        self.assertEqual(hd["X-Hub-Signature-256"], self.m.sign(w["secret"], json.dumps(body, ensure_ascii=False, sort_keys=True).encode()))
        self.assertEqual(run(self.m.deliver({"event": "layout", "keys": []})), 0)    # not subscribed

    # ------------------------------------------------------------ adapter
    def test_conflicts(self):
        a, b = K1, K2
        self.hub.db.x("UPDATE features SET conflicts=? WHERE key=?", (json.dumps([b]), a))
        self.reg.reload()
        self.reg.set_state("adv_adapt_conflict_resolve", "off", 1, force=True)
        self.hub.adv.write(1, states={a: "on", b: "on"})
        self.reg.set_state("adv_adapt_conflict_resolve", "on", 1, force=True)     # the listener resolves it right away
        self.assertEqual(sum(self.reg.get(k)["state"] == "on" for k in (a, b)), 1)
        self.assertEqual(self.m.resolve_conflicts(), [])

    def test_self_heal(self):
        v = viewer(1, True)
        self.assertIn(K1, self.keys(v))
        for _ in range(3):
            self.m.entry_failed(K1, "credits", "boom")
        self.assertTrue(self.m.broken(K1, "credits"))
        m = self.hub.core.ui_manifest(v)
        self.assertNotIn(K1, [e["key"] for e in m["entries"]])
        self.assertTrue(any(x["hidden_reason"] == "failing" for x in m["hidden"]))
        self.m.heal(K1, "credits")
        self.assertIn(K1, self.keys(v))

    def test_smart_defaults(self):
        self.hub.db.x("UPDATE features SET tier=3 WHERE key=?", (K1,))
        self.reg.reload()
        self.assertEqual(self.m.stage(5), 1)
        self.assertNotIn(K1, self.keys(viewer(5)))
        self.hub.db.x("UPDATE users SET first_seen=? WHERE id=5", (time.time() - 30 * 86400,))
        self.assertEqual(self.m.stage(5), 3)
        self.assertIn(K1, self.keys(viewer(5)))
        self.assertIn(K1, self.keys(viewer(1, True)))                     # admins always see everything

    def test_usage_rank(self):
        self.hub.db.x("UPDATE users SET first_seen=? WHERE id=5", (time.time() - 30 * 86400,))
        v = viewer(5, surface="app")
        ents = [e for e in self.hub.core.ui_manifest(v)["entries"] if e["slot"] == "settings"]
        self.assertGreater(len(ents), 1)
        last = ents[-1]
        for _ in range(12):
            self.m.tap(5, last["key"], last["id"])
        ents2 = [e for e in self.hub.core.ui_manifest(v)["entries"] if e["slot"] == "settings"]
        self.assertLess(ents2.index(next(e for e in ents2 if e["key"] == last["key"])), len(ents2) - 1)

    def test_i18n(self):
        self.m.set_string(f"{K1}.credits.label", "en", "Credits")
        m = self.hub.core.ui_manifest(viewer(5, lang="en"))
        self.assertEqual(next(e for e in m["entries"] if e["key"] == K1)["label"], "Credits")
        m = self.hub.core.ui_manifest(viewer(5, lang="he"))
        self.assertEqual(next(e for e in m["entries"] if e["key"] == K1)["label"], "קרדיטים")
        self.assertTrue(any(x["key"] == f"{K1}.credits.label" and x["text"] == "Credits" for x in self.m.string_table("en")))

    def test_dark_aware(self):
        c = fit_color("#203040", "#0f1218")
        self.assertGreaterEqual(contrast(c, "#0f1218"), 4.5)
        self.assertGreaterEqual(contrast(fit_color("#f0f0a0", "#f6f7f4"), "#f6f7f4"), 4.5)
        self.reg.set_state("branding", "on", 1, with_deps=True, force=True)
        self.hub.admin.set_branding(color="#203040")
        self.assertIn("dark", self.hub.core.ui_manifest(viewer())["extras"].get("dark_aware", {}))

    def test_onboarding_and_whatsnew(self):
        steps = self.m.onboarding(viewer(5))
        self.assertGreaterEqual(len(steps), 2)
        self.assertTrue(steps[0]["title"].startswith("👋"))
        self.reg.set_state("download_page", "on", 1, force=True)
        drafts = self.m.whatsnew()
        self.assertTrue(any(d["key"] == "download_page" for d in drafts))
        self.reg.set_state("download_page", "off", 1, force=True)
        self.reg.set_state("download_page", "on", 1, force=True)
        self.assertEqual(sum(d["key"] == "download_page" for d in self.m.whatsnew()), 1)   # once a month
        d = next(d for d in self.m.whatsnew() if d["key"] == "download_page")
        with self.assertRaises(RegistryError):
            self.m.send_whatsnew(d["id"], 1)                               # broadcasts are off
        self.reg.set_state("broadcast", "on", 1, with_deps=True, force=True)
        r = self.m.send_whatsnew(d["id"], 1)
        self.assertTrue(r["broadcast"])

    def test_bot_hooks(self):
        from app.bot import Bot
        bot = Bot(self.hub)
        run(bot.handle({"update_id": 1, "message": {"message_id": 1, "chat": {"id": 5}, "from": {"id": 5}, "text": "/about"}}))
        self.assertEqual(self.m.live_now()["bot"], 1)

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        adm = {"id": 1, "is_admin": True}
        st, r = call(app, "GET", "/api/admin/advm", user=adm)
        self.assertEqual(st, 200)
        self.assertTrue(r["on"]["adv_state_graph"])
        self.assertEqual(call(app, "GET", "/api/admin/advm/graph", user=adm)[0], 200)
        self.assertEqual(call(app, "GET", "/api/admin/advm/widgets", user=adm)[0], 200)
        self.assertEqual(call(app, "POST", "/api/ui/tap", user={"id": 5, "is_admin": False}, body={"key": K1, "id": "credits"})[0], 200)
        self.assertEqual(call(app, "GET", "/api/ui/onboarding?surface=mini", user={"id": 5, "is_admin": False})[0], 200)
        self.reg.set_state("adv_state_graph", "off", 1, force=True)
        self.assertEqual(call(app, "GET", "/api/admin/advm/graph", user=adm)[0], 404)


if __name__ == "__main__":
    unittest.main()
