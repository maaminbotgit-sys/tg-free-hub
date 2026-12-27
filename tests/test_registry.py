"""The core (2.7.0): registry, state engine, dependencies, user-control policy, layouts, surface adapter, native gate."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.db import DB  # noqa: E402
from app.registry import (Conflict, Core, HasDependents, Locked, NeedsDeps, RegistryError, Viewer,  # noqa: E402
                          cmd, register_feature, row)
from app.registry import layout as L  # noqa: E402
from app.registry import surfaces as sf  # noqa: E402


def man(*feats):
    base = {"name": "", "category": "🧪 test", "origin": "new", "build_status": "planned", "default_state": "off",
            "surfaces": ["bot", "app", "mini"], "requires": [], "native_app_only": False, "min_app_version": None,
            "tier": None, "user_control": "hide"}
    return {"features": [{**base, "name": f["key"], **f} for f in feats]}


def core(*feats, db=None):
    return Core(db or DB(":memory:"), manifest=man(*feats))


class MigrationTests(unittest.TestCase):
    def test_backup_once_and_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            db = DB(os.path.join(d, "hub.db"))
            c = Core(db, backup_dir=os.path.join(d, "bk"), manifest=man({"key": "a"}, {"key": "b", "default_state": "on"}))
            self.assertTrue(c.reg.report["first"])
            self.assertTrue(os.path.exists(c.reg.report["backup"]))
            c.reg.set_state("a", "on", 1)
            c2 = Core(db, backup_dir=os.path.join(d, "bk"), manifest=man({"key": "a"}, {"key": "b"}, {"key": "c"}))
            self.assertFalse(c2.reg.report["first"])           # no second backup, no reset
            self.assertEqual(c2.reg.report["added"], 1)
            self.assertEqual(c2.reg.state("a"), "on")            # changed states survive
            self.assertEqual(c2.reg.state("b"), "on")
            self.assertEqual(len(os.listdir(os.path.join(d, "bk"))), 1)

    def test_old_switches_are_kept(self):
        from tests.test_features import make_hub
        hub = make_hub()
        self.assertEqual(hub.core.reg.state("credits_footer"), "on")
        self.assertEqual(len(hub.core.reg.keys()), 808)       # 684 + 2 + 19 + 16 + 14 + 15 (2.34.0) + 2 (2.35.0) + 9 (2.39.0) + 12 (2.40.0) + 2 (2.40.3) + 8 (2.40.4) + 1 (2.40.5) + 2 (2.41.0) + 1 (2.42.0) + 1 (2.42.1) + 2 (2.43.0) + 3 (2.44.0) + 1 (2.45.0) + 1 (2.46.0) + 1 (2.47.0) + 2 (2.49.0) + 1 (2.50.0) + 1 (2.51.0) + 2 (2.51.1) + 1 (2.51.2) + 3 (2.51.3) + 1 (2.51.4) + 1 (2.51.6)
        hub.features.set_state("maintenance_mode", "on")
        self.assertTrue(hub.core.reg.is_on("maintenance_mode"))
        # rolling back to the old system (registry_enabled=0) finds the same state
        hub.core.reg.set_enabled(False)
        hub.features._cache.clear()
        self.assertTrue(hub.features.on("maintenance_mode"))
        hub.core.reg.set_enabled(True)


class StateEngineTests(unittest.TestCase):
    def setUp(self):
        self.c = core({"key": "a"}, {"key": "b", "requires": ["a"]}, {"key": "c", "requires": ["b"]},
                      {"key": "x", "conflicts": ["y"]}, {"key": "y"})
        self.r = self.c.reg

    def test_needs_and_with_deps(self):
        with self.assertRaises(NeedsDeps) as e:
            self.r.set_state("c", "on", 1)
        self.assertEqual(e.exception.needs, ["a", "b"])
        self.assertEqual(self.r.state("a"), "off")              # nothing changed (atomic)
        res = self.r.set_state("c", "on", 1, with_deps=True)
        self.assertEqual({k for k, _, _ in res["changes"]}, {"a", "b", "c"})
        self.assertTrue(self.r.is_on("c"))

    def test_dependents_warning_and_effective_off(self):
        self.r.set_state("c", "on", 1, with_deps=True)
        with self.assertRaises(HasDependents) as e:
            self.r.set_state("a", "off", 1)
        self.assertEqual(set(e.exception.dependents), {"b", "c"})
        self.r.set_state("a", "off", 1, force=True)
        self.assertEqual(self.r.state("c"), "on")               # its own switch is untouched...
        self.assertFalse(self.r.is_on("c"))                     # ...but it does not run without a
        self.r.set_state("a", "on", 1)
        self.assertTrue(self.r.is_on("c"))                       # back as it was

    def test_conflict(self):
        self.r.set_state("y", "on", 1)
        with self.assertRaises(Conflict):
            self.r.set_state("x", "on", 1)

    def test_undo_and_audit_and_rev(self):
        rev = self.r.rev()
        res = self.r.set_state("a", "on", 7)
        self.assertGreater(self.r.rev(), rev)
        log = self.r.audit(5)
        self.assertEqual((log[0]["key"], log[0]["old"], log[0]["new"], log[0]["by_uid"]), ("a", "off", "on", 7))
        self.r.undo(res["batch"], 7)
        self.assertEqual(self.r.state("a"), "off")
        with self.assertRaises(RegistryError):
            self.r.undo(res["batch"], 7)                          # once
        res = self.r.set_state("a", "on", 7)
        self.r.db.x("UPDATE audit_log SET ts=ts-100 WHERE batch=?", (res["batch"],))
        with self.assertRaises(RegistryError):
            self.r.undo(res["batch"], 7)                          # too late

    def test_dry_run_changes_nothing(self):
        p = self.r.set_many(["a", "b"], "on", 1, dry_run=True)
        self.assertEqual(len(p["changes"]), 2)
        self.assertEqual(self.r.state("a"), "off")

    def test_cancelled_keeps_data_and_comes_back(self):
        self.r.set_state("a", "cancelled", 1)
        self.assertFalse(self.r.is_on("a"))
        self.r.set_state("a", "on", 1)
        self.assertTrue(self.r.is_on("a"))

    def test_per_surface(self):
        self.r.set_state("a", "on", 1)
        self.r.set_state("a", "off", 1, surface="bot")
        self.assertFalse(self.r.is_on("a", "bot"))
        self.assertTrue(self.r.is_on("a", "app"))
        self.assertTrue(self.r.is_on("a"))

    def test_auto_off_after_three_crashes(self):
        told = []
        self.r.on_auto_off = lambda k, e: told.append(k)
        self.r.set_state("a", "on", 1)
        for _ in range(2):
            with self.r.guard("a"):
                raise ValueError("boom")
        self.assertTrue(self.r.is_on("a"))
        with self.r.guard("a"):
            raise ValueError("boom")
        self.assertFalse(self.r.is_on("a"))
        self.assertEqual(told, ["a"])
        self.assertFalse(self.r.health()["ok"])

    def test_ok_resets_streak(self):
        self.r.set_state("a", "on", 1)
        self.r.report_failure("a", "x")
        self.r.report_failure("a", "x")
        with self.r.guard("a"):
            pass
        self.r.report_failure("a", "x")
        self.assertTrue(self.r.is_on("a"))

    def test_cycles(self):
        c = core({"key": "p", "requires": ["q"]}, {"key": "q", "requires": ["p"]})
        self.assertEqual(len(c.reg.cycles()), 1)
        c.reg.set_many(["p", "q"], "on", 1, with_deps=True)
        self.assertFalse(c.reg.is_on("p"))                       # a cycle never runs

    def test_export_import(self):
        self.r.set_state("a", "on", 1)
        exp = self.r.export()
        self.r.set_state("a", "off", 1, force=True)
        res = self.r.import_(exp, 1)
        self.assertEqual(res["changed"], 1)
        self.assertEqual(self.r.state("a"), "on")
        with self.assertRaises(RegistryError):
            self.r.import_({"states": "x"}, 1)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.c = core({"key": "h", "default_state": "on", "user_control": "hide"},
                      {"key": "r", "default_state": "on", "user_control": "arrange"},
                      {"key": "l", "default_state": "on", "user_control": "locked"})
        self.p = self.c.policy

    def test_closed_by_default(self):
        self.assertEqual(self.p.get()["master"], "off")
        with self.assertRaises(Locked):
            self.p.set_pref(5, "h", hidden=True, surface="app")
        self.assertEqual(self.p.items_for(5, "app"), [])

    def test_levels_enforced(self):
        self.p.set(1, master="on", per_surface={"app": "on"})
        with self.assertRaises(Locked):
            self.p.set_pref(5, "l", hidden=True, surface="app")        # 🔒 -> 403
        with self.assertRaises(Locked):
            self.p.set_pref(5, "h", label="x", surface="app")          # 👁 cannot rename
        with self.assertRaises(Locked):
            self.p.set_pref(5, "h", hidden=True, surface="bot")        # bot surface still closed
        self.p.set_pref(5, "h", hidden=True, surface="app")
        self.p.set_pref(5, "r", order=3, label="  שם   חדש ", surface="app")
        self.assertFalse(self.p.effective(5, "h", "app"))
        self.assertTrue(self.p.effective(6, "h", "app"))               # only for this user
        self.assertEqual(self.p.arrangement(5, "app")["r"], {"order": 3, "label": "שם חדש"})
        self.assertEqual([i["key"] for i in self.p.items_for(5, "app")], ["r", "h"])  # never the locked; r has order 3

    def test_master_off_suspends_and_keeps(self):
        self.p.set(1, master="on", per_surface={"app": "on"})
        self.p.set_pref(5, "h", hidden=True, surface="app")
        self.p.set(1, master="off")
        self.assertTrue(self.p.effective(5, "h", "app"))               # suspended
        self.p.set(1, master="on")
        self.assertFalse(self.p.effective(5, "h", "app"))              # back, not deleted

    def test_admin_off_hides_everywhere_and_pref_returns(self):
        self.p.set(1, master="on", per_surface={"app": "on"})
        self.p.set_pref(5, "h", hidden=True, surface="app")
        self.c.reg.set_state("h", "off", 1)
        self.assertNotIn("h", [i["key"] for i in self.p.items_for(5, "app")])
        with self.assertRaises(Locked):
            self.p.set_pref(5, "h", hidden=False, surface="app")
        self.c.reg.set_state("h", "on", 1)
        self.assertTrue([i for i in self.p.items_for(5, "app") if i["key"] == "h"][0]["hidden"])

    def test_reset_and_presets(self):
        self.p.set(1, master="on", per_surface={"app": "on"})
        self.p.set_pref(5, "h", hidden=True, surface="app")
        self.assertEqual(self.p.reset(5), 1)
        self.assertTrue(self.p.effective(5, "h", "app"))
        res = self.p.apply_preset("locked", 1)
        self.assertEqual(res["changed"], 2)
        self.assertEqual(self.p.items_for(5, "app"), [])
        self.c.reg.undo(res["batch"], 1)
        self.assertEqual(self.c.reg.get("r")["user_control"], "arrange")
        self.p.apply_preset("moderate", 1)
        self.assertEqual(self.c.reg.get("r")["user_control"], "hide")
        self.assertEqual(self.c.reg.get("l")["user_control"], "locked")


class AdapterTests(unittest.TestCase):
    def setUp(self):
        sf.clear()
        self.c = core({"key": "f1", "default_state": "on"}, {"key": "f2"},
                      {"key": "nat", "default_state": "on", "surfaces": ["app"], "native_app_only": True,
                       "min_app_version": "2.0.0", "capability": "haptics"})
        register_feature("f1", bot=[cmd("one", "אחת"), sf.callback("f1:")], app=[row("r1", "שורה")],
                         mini=[row("r1", "שורה")])
        register_feature("f2", bot=[cmd("two", "שתיים")], app=[row("r2", "שורה 2")])
        register_feature("nat", app=[row("n", "native")])

    def tearDown(self):
        sf.clear()
        from app.registry import register_core_entries
        register_core_entries()

    def test_only_active_entries(self):
        v = Viewer("bot", 5)
        ids = [e["id"] for e in sf.entries_for(self.c.reg, self.c.policy, v)]
        self.assertIn("one", ids)
        self.assertNotIn("two", ids)
        self.assertEqual(sf.callback_owner("f1:x"), "f1")
        self.assertEqual(sf.command_owner("two"), "f2")
        self.c.reg.set_state("f2", "on", 1)
        self.assertIn("two", [c for c, _ in sf.bot_commands(self.c.reg, self.c.policy, False)])

    def test_native_gate(self):
        old = Viewer.from_headers("app", 5, False, "1.9.0", "haptics")
        new_no_cap = Viewer.from_headers("app", 5, False, "2.1.0", "")
        good = Viewer.from_headers("app", 5, False, "2.1.0", "haptics, share")
        a, needs = sf.active_keys(self.c.reg, self.c.policy, old)
        self.assertNotIn("nat", a)
        self.assertEqual(needs[0]["reason"], "needs_update")
        self.assertNotIn("nat", sf.active_keys(self.c.reg, self.c.policy, new_no_cap)[0])
        self.assertIn("nat", sf.active_keys(self.c.reg, self.c.policy, good)[0])
        self.assertNotIn("nat", sf.active_keys(self.c.reg, self.c.policy, Viewer("mini", 5))[0])

    def test_manifest_and_etag(self):
        v = Viewer("app", 5, False, "2.1.0", frozenset())
        m = self.c.ui_manifest(v)
        self.assertIn("f1", m["features"])
        home = m["layouts"]["app_home"]["slots"]
        self.assertIn("r1", [i["id"] for s in home for i in s["items"]])
        e1 = self.c.etag(v)
        self.assertEqual(e1, self.c.etag(v))
        self.c.reg.set_state("f2", "on", 1)
        self.assertNotEqual(e1, self.c.etag(v))
        self.assertNotEqual(self.c.etag(v), self.c.etag(Viewer("app", 5, True, "2.1.0", frozenset())))

    def test_personal_hide_removes_entry(self):
        self.c.policy.set(1, master="on", per_surface={"app": "on"})
        self.c.policy.set_pref(5, "f1", hidden=True, surface="app")
        m = self.c.ui_manifest(Viewer("app", 5))
        self.assertNotIn("f1", m["features"])
        self.assertIn("f1", self.c.ui_manifest(Viewer("app", 6))["features"])


class LayoutTests(unittest.TestCase):
    def setUp(self):
        sf.clear()
        self.c = core({"key": "f1", "default_state": "on"}, {"key": "f2", "default_state": "on"})
        register_feature("f1", bot=[sf.button("b1", "1", "f1:go")], app=[row("r1", "שורה 1")])
        register_feature("f2", bot=[sf.button("b2", "2", "f2:go")], app=[row("r2", "שורה 2")])

    def tearDown(self):
        sf.clear()
        from app.registry import register_core_entries
        register_core_entries()

    def test_position_kept_when_off_and_back(self):
        lay = L.default_layout("app_home")
        home = next(s for s in lay["slots"] if s["id"] == "home")
        home["items"].reverse()                           # r2 first
        v = self.c.layouts.save("app_home", lay, 1)
        self.c.layouts.publish("app_home", v["version"], 1)
        order = lambda: [i["id"] for s in self.c.ui_manifest(Viewer("app", 5))["layouts"]["app_home"]["slots"] for i in s["items"]]  # noqa: E731
        self.assertEqual(order(), ["r2", "r1"])
        self.c.reg.set_state("f2", "off", 1)
        self.assertEqual(order(), ["r1"])                 # gone, no empty slot left
        self.c.reg.set_state("f2", "on", 1)
        self.assertEqual(order(), ["r2", "r1"])           # back in its place

    def test_validation(self):
        self.assertEqual(L.validate("app_home", L.default_layout("app_home")), [])
        bad = {"slots": [{"id": "nowhere", "items": []}]}
        self.assertTrue(L.validate("app_home", bad))
        row9 = {"slots": [{"id": "main", "items": [{"feature_key": "f1", "entry": "b1", "row": 0}] * 9}]}
        errs = L.validate("bot_keyboards", row9)
        self.assertTrue(any("עד 8" in e for e in errs))
        with self.assertRaises(RegistryError):
            self.c.layouts.save("app_home", bad, 1)

    def test_versions_and_reset(self):
        lay = L.default_layout("app_home")
        v1 = self.c.layouts.save("app_home", lay, 1)["version"]
        self.c.layouts.publish("app_home", v1, 1)
        v2 = self.c.layouts.save("app_home", lay, 1)["version"]
        self.assertEqual(self.c.layouts.get("app_home")["version"], v1)        # a draft is not live
        self.c.layouts.publish("app_home", v2, 1)
        self.assertEqual(self.c.layouts.get("app_home")["version"], v2)
        self.c.layouts.publish("app_home", v1, 1)                               # rollback
        self.assertEqual(self.c.layouts.get("app_home")["version"], v1)
        self.c.layouts.reset("app_home", 1)
        self.assertEqual(len(self.c.layouts.versions("app_home")), 3)

    def test_new_items_go_to_new_slot(self):
        lay = {"slots": [{"id": "home", "items": [{"feature_key": "f1", "entry": "r1"}]}, {"id": "new", "items": []}]}
        v = self.c.layouts.save("app_home", lay, 1)
        self.c.layouts.publish("app_home", v["version"], 1)
        slots = self.c.ui_manifest(Viewer("app", 5))["layouts"]["app_home"]["slots"]
        self.assertEqual([(s["id"], [i["id"] for i in s["items"]]) for s in slots], [("home", ["r1"]), ("new", ["r2"])])


if __name__ == "__main__":
    unittest.main()
