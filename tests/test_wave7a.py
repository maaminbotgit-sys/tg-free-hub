"""Wave 7 part A (2.17.0): groups and scans."""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from tests.test_features import make_hub  # noqa: E402

KEYS = ["group_ranking", "group_search_name", "group_last_info", "scheduled_scan", "group_pause", "group_priority", "group_blacklist",
        "group_health", "group_new_alert", "scan_resume", "scan_speed_adapt", "scan_dry_run", "scan_report", "channel_forward_rules",
        "store_health_check"]


def run(c):
    return asyncio.run(c)


class Counts:
    def __init__(self, total):
        self.total = total


class FakeClient:
    def __init__(self):
        self.forwarded = []

    async def get_messages(self, ent, limit=0, min_id=0, filter=None, ids=None):
        if ids is not None:
            return [None if i % 2 else SimpleNamespace(id=i) for i in ids]
        return Counts(7 if filter is None else 3)

    async def forward_messages(self, target, message):
        self.forwarded.append((target, message))


class GroupsTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.g = self.hub.groups
        self.db = self.hub.db
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)
        for cid, title in ((-100, "קבוצה א"), (-200, "קבוצה ב")):
            self.db.x("INSERT INTO tg_groups(chat_id,title,total,synced_at) VALUES(?,?,?,?)", (cid, title, 10, time.time()))
        self.client = FakeClient()

        async def client():
            return self.client

        async def resolve(ref):
            return SimpleNamespace(id=-100), -100, "קבוצה א"
        self.hub.tguser.client = client
        self.hub.tguser.resolve = resolve

    def test_existing_behaviour_seeded_on(self):
        hub = make_hub()
        for k in ("scan_resume", "scan_speed_adapt"):
            self.assertEqual(hub.core.reg.state(k), "on", k)

    def test_conf_search_priority_pause(self):
        self.g.set_conf(-200, priority=3, paused=True, every="day")
        gs = self.g.groups()
        self.assertEqual(gs[0]["chat_id"], -200)                     # priority first
        self.assertTrue(self.g.paused(-200))
        self.assertEqual([x["chat_id"] for x in self.g.groups("ה ב")], [-200])
        with self.assertRaises(ValueError):
            self.g.set_conf(-100, every="sometimes")
        self.hub.core.reg.set_state("group_pause", "off", 1, force=True)
        self.assertFalse(self.g.paused(-200))

    def test_blacklist_keeps_files_out_of_the_catalog(self):
        for i, (cid, sender) in enumerate(((-100, 5), (-100, 666), (-200, 5))):
            self.db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,sender_id,text,kind,file_name,size,mime,duration) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (cid, i + 1, time.time(), "2026-01-01", sender, "", "video", f"Movie Number {i} 2020 1080p.mkv", 900 * 2**20, "video/x-matroska", 5400))
        self.g.block("sender", 666)
        self.g.block("chat", -200)
        r = self.hub.movies.build()
        self.assertEqual(r["blocked"], 2)
        self.assertEqual({x["chat_id"] for x in self.db.q("SELECT chat_id FROM movie_sources")}, {-100})

    def test_dry_run_rules_store_health_and_reports(self):
        import types
        mods = {n: sys.modules.get(n) for n in ("telethon", "telethon.tl", "telethon.tl.types")}
        t = types.ModuleType("telethon.tl.types")
        t.InputMessagesFilterVideo = lambda: "video-filter"
        sys.modules.update({"telethon": types.ModuleType("telethon"), "telethon.tl": types.ModuleType("telethon.tl"), "telethon.tl.types": t})
        try:
            r = run(self.g.dry_run("x"))
        finally:
            for n, m in mods.items():
                if m is None:
                    sys.modules.pop(n, None)
                else:
                    sys.modules[n] = m
        self.assertEqual((r["messages"], r["videos"]), (7, 3))
        self.assertEqual(self.g.runs(1)[0]["dry"], 1)
        self.g.add_rule(-100, -999, min_mb=10)
        big = SimpleNamespace(kind="video", size=50 * 2**20, sender_id=5)
        small = SimpleNamespace(kind="video", size=2**20, sender_id=5)
        self.assertEqual(run(self.g.on_new_message(-100, "m1", big)), 1)
        self.assertEqual(run(self.g.on_new_message(-100, "m2", small)), 0)
        self.assertEqual(self.client.forwarded, [(-999, "m1")])
        self.hub.movies.set_store(-555, "מחסן")
        self.db.x("INSERT INTO movies(id,key,type,title,n_sources,added) VALUES(1,'movie:x','movie','x',2,0)")
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,size) VALUES(1,'a','lib',-555,1,1)")
        self.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,size) VALUES(1,'b','lib',-555,2,1)")
        h = run(self.g.store_health())
        self.assertEqual((h["movies"]["checked"], h["movies"]["missing"]), (2, 1))

    def test_scheduled_scans(self):
        started = []
        self.hub.tguser.configured = lambda: True
        self.hub.jobs.start_sync = lambda uid, ref: started.append(ref)
        self.g.set_conf(-100, every="hour")
        self.g.set_conf(-200, every="hour", paused=True)
        self.db.x("UPDATE group_conf SET next_at=0")
        self.assertEqual(run(self.g.due_scans()), 1)
        self.assertEqual(started, ["-100"])
        self.assertEqual(run(self.g.due_scans()), 0)                  # not due again yet

    def test_health_numbers(self):
        h = self.g.health(-100)
        self.assertEqual(set(h), {"files", "titles_sources", "broken", "broken_pct", "unparsed", "unparsed_pct"})


if __name__ == "__main__":
    unittest.main()
