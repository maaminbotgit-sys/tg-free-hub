"""Wave 9 part A (2.24.0): the ⭐ extensions of the banner, the layouts, the state engine and operations."""
import asyncio
import json
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import features  # noqa: E402
from app.adv import COUNTERS, cron_match, layout_diff, normalize_layout, schedule_want  # noqa: E402
from app.adv_schema import SCHEMAS, check  # noqa: E402
from app.registry import Viewer  # noqa: E402
from app.registry.layout import default_layout  # noqa: E402
from app.registry.store import RegistryError  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = open(os.path.join(os.path.dirname(__file__), "wave9a_keys.txt"), encoding="utf-8").read().split()


def run(c):
    return asyncio.run(c)


class AdvA(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.a = self.hub.adv
        self.reg = self.hub.core.reg
        self.reg.set_many(KEYS, "on", 1, with_deps=True)
        self.k1, self.k2 = "credits_footer", "public_status_page"

    def test_keys_live(self):
        for k in KEYS:
            self.assertIn(k, features.LIVE, k)
            self.assertTrue(self.reg.is_on(k), k)

    # ------------------------------------------------------------ snapshots, restore, rollback, auto backup
    def test_snapshot_restore_atomic(self):
        self.reg.set_state(self.k1, "on", 1, force=True)
        sid = self.a.snapshot("x", by=1)
        self.reg.set_state(self.k1, "off", 1, force=True)
        self.reg.set_level([self.k1], "hide", 1)
        d = self.a.snap_diff(sid)
        self.assertEqual(d["count"], 2)
        r = self.a.restore(sid, 1)
        self.assertEqual(self.reg.get(self.k1)["state"], "on")
        self.assertEqual(self.reg.get(self.k1)["user_control"], "locked")
        self.assertTrue(r["batch"] and r["before"])
        self.assertEqual(self.a.snap_diff(sid)["count"], 0)
        self.reg.undo(r["batch"], 1)                                     # a restore can be undone for 30 seconds
        self.assertEqual(self.reg.get(self.k1)["state"], "off")

    def test_write_rolls_back(self):
        before = self.reg.get(self.k1)["state"]
        orig = self.a._publish_version

        def boom(s, v):
            raise RuntimeError("x")
        self.a._publish_version = boom
        self.hub.core.layouts.save("app_home", default_layout("app_home"), 1)
        with self.assertRaises(RuntimeError):
            self.a.write(1, states={self.k1: "off" if before == "on" else "on"}, layouts={"app_home": 1})
        self.a._publish_version = orig
        self.assertEqual(self.reg.get(self.k1)["state"], before)
        self.assertEqual(self.hub.db.one("SELECT state FROM features WHERE key=?", (self.k1,))["state"], before)

    def test_auto_backup_on_big_change(self):
        keys = [f["key"] for f in self.reg.all() if f["state"] == "off" and not f["requires"]][:12]
        n0 = len(self.a.snapshots("auto"))
        self.reg.set_many(keys, "on", 1, with_deps=True)
        self.assertEqual(len(self.a.snapshots("auto")), n0 + 1)
        self.reg.set_many(keys[:3], "off", 1, force=True)                 # small: no backup
        self.assertEqual(len(self.a.snapshots("auto")), n0 + 1)

    def test_hourly_rollback(self):
        sid = self.a.hourly()
        self.assertTrue(sid)
        self.assertIsNone(self.a.hourly())                                # once an hour
        self.assertTrue(any(t["id"] == sid for t in self.a.timeline()))

    # ------------------------------------------------------------ kill switch
    def test_kill_switch(self):
        self.reg.set_state(self.k1, "on", 1, force=True)
        plan = self.a.kill(dry_run=True)
        self.assertIn(self.k1, plan["keys"])
        self.assertNotIn("adv_state_kill_switch", plan["keys"])
        r = self.a.kill(1)
        self.assertEqual(self.reg.get(self.k1)["state"], "off")
        self.assertTrue(self.reg.is_on("adv_state_kill_switch"))
        self.assertTrue(self.a.killed())
        with self.assertRaises(RegistryError):
            self.a.kill(1)
        self.a.unkill(1)
        self.assertEqual(self.reg.get(self.k1)["state"], "on")
        self.assertIsNone(self.a.killed())
        self.assertGreater(r["count"], 0)
        self.assertFalse(self.a.set_critical(self.k1, False))
        self.assertTrue(self.a.set_critical(self.k1, True))
        with self.assertRaises(RegistryError):
            self.a.set_critical("adv_state_kill_switch", False)

    # ------------------------------------------------------------ scenes
    def test_scenes(self):
        names = {s["name"] for s in self.a.scenes()}
        self.assertTrue({"shabbat", "kids", "load", "maintenance"} <= names)
        r = self.a.activate_scene("maintenance", 1)
        self.assertEqual(self.reg.get("maintenance_mode")["state"], "on")
        self.assertEqual(self.a.active_scene()["name"], "maintenance")
        self.a.leave_scene(1)
        self.assertEqual(self.reg.get("maintenance_mode")["state"], "off")
        self.assertTrue(r["snap"])
        self.reg.set_state(self.k1, "on", 1, force=True)
        name = self.a.save_scene("שלי", 1, keys=[self.k1])
        self.reg.set_state(self.k1, "off", 1, force=True)
        self.a.activate_scene(name, 1)
        self.assertEqual(self.reg.get(self.k1)["state"], "on")
        self.a.activate_scene("maintenance", 1)                           # a second scene: the first one is undone first
        self.a.leave_scene(1)
        self.assertEqual(self.reg.get(self.k1)["state"], "off")

    # ------------------------------------------------------------ pending changes (atomic)
    def test_apply_atomic(self):
        lay = default_layout("app_home")
        r = self.a.apply({self.k1: "on", self.k2: "on"}, {"app_home": lay}, 1, with_deps=True)
        self.assertTrue(r["batch"])
        self.assertTrue(self.reg.get(self.k1)["state"] == "on" and self.reg.get(self.k2)["state"] == "on")
        self.assertTrue(self.hub.core.layouts.get("app_home")["version"] >= 1)
        bad = {"slots": [{"id": "nowhere", "items": []}]}
        st = self.reg.get(self.k1)["state"]
        with self.assertRaises(RegistryError):
            self.a.apply({self.k1: "off"}, {"app_home": bad}, 1)
        self.assertEqual(self.reg.get(self.k1)["state"], st)              # nothing was written
        dry = self.a.apply({self.k1: "off"}, {}, 1, dry_run=True)
        self.assertEqual(dry["changes"], [(self.k1, "on", "off")])

    # ------------------------------------------------------------ dry run
    def test_dry_run(self):
        self.reg.set_state(self.k1, "on", 1, force=True)
        r = self.a.dry_run([self.k1], "off")
        self.assertEqual(r["changes"][0]["key"], self.k1)
        self.assertGreaterEqual(r["buttons_count"], 1)
        self.assertEqual(self.reg.get(self.k1)["state"], "on")             # nothing done

    # ------------------------------------------------------------ schedules
    def test_cron_and_windows(self):
        t = datetime(2026, 12, 18, 21, 30)          # a Friday (dow 5)
        self.assertTrue(cron_match("* 20-23 * * 5", t))
        self.assertFalse(cron_match("* 20-23 * * 6", t))
        self.assertTrue(cron_match("*/15 21 18 12 *", t))
        self.assertTrue(schedule_want({"start": "20:00", "end": "02:00", "days": "5"}, t))
        self.assertTrue(schedule_want({"start": "20:00", "end": "02:00", "days": "5"}, datetime(2026, 12, 19, 1, 0)))
        self.assertFalse(schedule_want({"start": "20:00", "end": "02:00", "days": "5"}, datetime(2026, 12, 19, 3, 0)))
        self.assertIsNone(schedule_want({"until": "2026-12-01"}, t))

    def test_schedule_tick(self):
        k = self.k1
        self.reg.set_state(k, "off", 1, force=True)
        self.a.set_schedule(k, days="0123456", start="00:00", end="23:59")
        self.assertEqual(self.reg.get(k)["state"], "on")
        self.reg.set_state(k, "off", 1, force=True)                       # a manual change stays until the schedule changes
        self.assertEqual(self.a.tick_schedules(), [])
        self.assertEqual(self.reg.get(k)["state"], "off")
        self.a.set_schedule(k, until="2020-01-01")
        self.assertEqual(self.a.schedules(), [])
        with self.assertRaises(RegistryError):
            self.a.set_schedule(k, cron="99 * * * *")
        with self.assertRaises(RegistryError):
            self.a.set_schedule(k, start="10:00")

    # ------------------------------------------------------------ per surface
    def test_per_surface(self):
        self.reg.set_state(self.k1, "on", 1, force=True)
        self.reg.set_state(self.k1, "off", 1, surface="bot")
        self.assertFalse(self.reg.is_on(self.k1, "bot"))
        self.assertTrue(self.reg.is_on(self.k1, "app"))
        self.a.surfaces_all(self.k1, None, 1)
        self.assertTrue(self.reg.is_on(self.k1, "bot"))
        self.assertEqual(self.reg.get(self.k1)["surface_states"], {})

    # ------------------------------------------------------------ layouts
    def test_layout_diff_history_restore(self):
        L = self.hub.core.layouts
        a = default_layout("mini_home")
        v1 = L.save("mini_home", a, 1)["version"]
        b = json.loads(json.dumps(a))
        slot = next(s for s in b["slots"] if s["items"])
        slot["items"][0]["label"] = "שם אחר"
        slot["items"].reverse()
        v2 = L.save("mini_home", b, 1)["version"]
        d = self.a.layout_compare("mini_home", v1, v2)["diff"]
        self.assertTrue(d["changed"])
        self.assertEqual(len(self.a.layout_history("mini_home")), 2)
        L.publish("mini_home", v2, 1)
        r = self.a.layout_restore("mini_home", v1, 1)
        self.assertEqual(layout_diff(L.get("mini_home")["layout"], a)["count"], 0)
        self.assertEqual(r["version"], 3)

    def test_templates(self):
        self.reg.set_many([self.k1, self.k2, "download_page"], "on", 1, with_deps=True)
        for name in ("netflix", "music", "minimal", "kids"):
            lay = self.a.build_template("mini_home", name)
            self.assertEqual(self.hub.core.layouts.reg.problems("layout", ("mini_home", lay)), [])
        self.reg.set_state("download_page", "off", 1, force=True)
        lay = self.a.build_template("mini_home", "kids")
        refs = {it["feature_key"] for s in lay["slots"] for it in s["items"]}
        self.assertNotIn("download_page", refs)                           # only active ideas
        self.assertTrue(all(it["size"] == "l" for s in lay["slots"] for it in s["items"]))
        v = self.a.apply_template("mini_home", "minimal", 1)
        self.assertFalse(v["published"])

    def test_folders(self):
        self.reg.set_many([self.k1, self.k2], "on", 1, with_deps=True)
        lay = default_layout("mini_home")
        items = [it for s in lay["slots"] for it in s["items"] if it["feature_key"] in (self.k1, self.k2)]
        for s in lay["slots"]:
            s["items"] = [it for it in s["items"] if it not in items]
        lay["slots"].insert(0, {"id": "folder:info", "title": "מידע", "icon": "ℹ️", "max": 0, "items": items})
        L = self.hub.core.layouts
        L.publish("mini_home", L.save("mini_home", lay, 1)["version"], 1)
        m = self.hub.core.ui_manifest(Viewer("mini", 5, False, "", set()))
        f = [e for e in m["entries"] if e["key"] == self.k1][0]
        self.assertEqual(f["folder"]["title"], "מידע")
        self.assertEqual(m["layouts"]["mini_home"]["slots"][0]["kind"], "folder")
        self.reg.set_state("adv_layout_folders", "off", 1, force=True)
        m = self.hub.core.ui_manifest(Viewer("mini", 5, False, "", set()))
        self.assertNotIn("folder", [e for e in m["entries"] if e["key"] == self.k1][0])

    def test_normalize(self):
        self.reg.set_many([self.k1, self.k2], "on", 1, with_deps=True)
        lay = default_layout("mini_home")
        lay["slots"][0]["items"].append({"feature_key": "nope", "entry": "x"})
        lay["slots"][0]["items"][0]["row"] = 7
        out, notes = normalize_layout("mini_home", lay, self.reg, None)
        self.assertTrue(notes)
        self.assertTrue(all(it["feature_key"] != "nope" for s in out["slots"] for it in s["items"]))
        L = self.hub.core.layouts
        base = default_layout("mini_home")
        for s in base["slots"]:
            s["items"] = [it for it in s["items"] if it["feature_key"] != self.k2]
        self.reg.set_state(self.k2, "off", 1, force=True)
        L.publish("mini_home", L.save("mini_home", base, 1)["version"], 1)
        self.reg.set_state(self.k2, "on", 1, force=True)                 # the listener puts it in its own slot
        refs = {(it["feature_key"], s["id"]) for s in L.get("mini_home")["layout"]["slots"] for it in s["items"]}
        self.assertIn((self.k2, "settings"), refs)

    def test_empty_hide(self):
        self.reg.set_state("download_page", "on", 1, force=True)
        self.hub.s.public_url = ""
        v = Viewer("app", 1, True, "", set())
        m = self.hub.core.ui_manifest(v)
        self.assertNotIn("download_page", [e["key"] for e in m["entries"]])
        self.assertEqual(m["hidden"][0]["hidden_reason"], "empty")
        self.hub.s.public_url = "https://x.co"
        m2 = self.hub.core.ui_manifest(v)
        self.assertIn("download_page", [e["key"] for e in m2["entries"]])
        self.assertNotEqual(self.hub.core.etag(v), "")
        self.assertIn(("download_page", "download"), COUNTERS)

    # ------------------------------------------------------------ schema
    def test_schema(self):
        self.assertEqual(self.a.manifest_problems(), [])
        bad = {"slots": [{"id": "home", "items": [{"feature_key": "x", "entry": "y", "size": "huge"}]}]}
        self.assertTrue(check(SCHEMAS["layout"], bad))
        with self.assertRaises(RegistryError):
            self.reg.import_({"states": {"credits_footer": "maybe"}}, 1)
        self.reg.set_state("adv_dev_schema_validate", "off", 1, force=True)
        self.reg.import_({"states": {"credits_footer": "maybe"}}, 1)        # off: the old behaviour (unknown values skipped)

    def test_palette_and_audit(self):
        p = self.a.palette("")
        self.assertTrue(any(s["id"] == "core:layout" for s in p["screens"]))
        self.assertTrue(any(x["id"] == "kill" for x in p["actions"]))
        self.reg.set_many([self.k1, self.k2], "off", 1, force=True)
        g = self.a.audit(5)
        self.assertTrue(g and g[0]["before"] and g[0]["after"])

    def test_health(self):
        r = run(self.a.health(True))
        self.assertEqual({x["id"] for x in r["lights"]}, {"bot", "db", "tmdb", "scans", "server"})
        self.assertIn(r["worst"], ("ok", "warn", "bad"))

    def test_bot(self):
        from app.bot import Bot
        bot = Bot(self.hub)
        tg = self.hub.tg
        self.reg.set_state(self.k1, "on", 1, force=True)
        run(bot.command(1, 1, "/whatif credits_footer"))
        self.assertIn("מה יקרה", tg.sent[-1][1])
        run(bot.command(1, 1, "/kill"))
        self.assertIn("מתג חירום", tg.sent[-1][1])
        run(bot.avb.callback(1, 1, "av:arm", "c"))
        run(bot.avb.callback(1, 1, "av:kill", "c"))
        self.assertEqual(self.reg.get(self.k1)["state"], "off")
        run(bot.avb.callback(1, 1, "av:unkill", "c"))
        self.assertEqual(self.reg.get(self.k1)["state"], "on")
        run(bot.command(1, 1, "/snap ראשון"))
        self.assertIn("נשמר", tg.sent[-1][1])
        self.assertFalse(run(bot.avb.command(2, 2, "/kill", "")))          # not an admin

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        adm = {"id": 1, "is_admin": True}
        st, r = call(app, "GET", "/api/admin/adv", user=adm)
        self.assertEqual(st, 200)
        self.assertTrue(r["on"]["adv_state_kill_switch"])
        self.assertEqual(call(app, "GET", "/api/admin/adv/health", user=adm)[0], 200)
        self.assertEqual(call(app, "POST", "/api/admin/adv/kill", user=adm, body={})[0], 400)
        self.assertEqual(call(app, "POST", "/api/admin/adv/snapshots", user=adm, body={"name": "a"})[0], 200)
        self.assertEqual(call(app, "POST", "/api/admin/adv/dry-run", user=adm, body={"keys": [self.k1], "state": "off"})[0], 200)
        self.assertEqual(call(app, "GET", "/api/admin/adv/layouts/app_home/history", user=adm)[0], 200)
        self.reg.set_state("adv_state_schedule", "off", 1, force=True)
        self.assertEqual(call(app, "GET", "/api/admin/adv/schedules", user=adm)[0], 404)


if __name__ == "__main__":
    unittest.main()
