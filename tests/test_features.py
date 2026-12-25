import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import conversations, insights  # noqa: E402
from app.ai import smart  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.bot import BTN_ADMIN, BTN_SEARCH, BTN_VIDEO, Bot  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.jobs import Jobs, JobError  # noqa: E402
from app.tguser import store as tgstore  # noqa: E402
from app.tguser.history import (HistoryError, fetch_all_group_history, flood_seconds,  # noqa: E402
                                is_transient, normalize_message)
from app.tguser.manager import TgUser  # noqa: E402
from tests.test_core import FakeClient, FakeTG, R  # noqa: E402


def run(c):
    return asyncio.run(c)


def ok(text="hi", usage=None):
    body = {"choices": [{"message": {"content": text}}]}
    if usage:
        body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1]}
    return R(200, body)


class FakeTG4(FakeTG):
    def __init__(self):
        super().__init__()
        self.docs = []

    async def send_document_bytes(self, chat_id, filename, data, caption=""):
        self.docs.append((chat_id, filename, data))

    async def send_photo_bytes(self, chat_id, data, caption="", reply_markup=None):
        self.photos = getattr(self, "photos", []) + [(chat_id, data, caption, reply_markup or {})]


def make_hub(routes=None, **sk):
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k", tg_api_id=1, tg_api_hash="h", **sk)
    db = DB(":memory:")
    tg = FakeTG4()
    router = AIRouter(db, "k", FakeClient(routes or [("groq", [ok()])]), 5)
    hub = Hub(s, db, tg, router)
    hub.jobs = Jobs(hub)
    return hub


# ---------------------------------------------------------------------------- smart routing
class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub([("groq", [ok("g")]), ("openrouter", [ok("o")]), ("cerebras", [ok("c")])])
        self.r = self.hub.router
        self.g = self.r.add_from_preset("groq", "gsk_key_aaaa1")
        self.o = self.r.add_from_preset("openrouter", "sk-or-key-bbb1")
        self.c = self.r.add_from_preset("cerebras", "csk_key_cccc1")

    def first(self, text, mode="smart"):
        self.r.set_mode(mode)
        return run(self.r.chat([{"role": "user", "content": text}])).provider

    def test_classify(self):
        self.assertEqual(smart.classify([{"role": "user", "content": "מה שלומך?"}]), "simple")
        self.assertEqual(smart.classify([{"role": "user", "content": "תכתוב לי קוד בפייתון שממיין רשימה"}]), "complex")
        self.assertEqual(smart.classify([{"role": "user", "content": "x" * 800}]), "complex")
        self.assertEqual(smart.classify([{"role": "user", "content": "```print(1)```"}]), "complex")

    def test_smart_mode_prefers_tier_by_task(self):
        self.r.update_provider(self.o, tier="fast")
        self.r.update_provider(self.c, tier="strong")
        self.assertEqual(self.first("שלום"), "openrouter")                      # simple -> fast tier
        self.assertEqual(self.first("תכתוב לי קוד לדוגמה"), "cerebras")          # complex -> strong tier

    def test_priority_fastest_cheapest_balanced(self):
        self.assertEqual(self.first("hi", "priority"), "groq")                  # priority 20
        self.db = self.hub.db
        self.db.x("UPDATE providers SET lat_ms=900 WHERE name='groq'")
        self.db.x("UPDATE providers SET lat_ms=120 WHERE name='cerebras'")
        self.db.x("UPDATE providers SET lat_ms=500 WHERE name='openrouter'")
        self.assertEqual(self.first("hi", "fastest"), "cerebras")
        self.r.update_provider(self.g, price_in=1, price_out=2)
        self.r.update_provider(self.o, price_in=0, price_out=0)
        self.r.update_provider(self.c, price_in=0.5, price_out=0.5)
        self.assertEqual(self.first("hi", "cheapest"), "openrouter")
        self.db.x("UPDATE usage_daily SET calls=0")
        self.r.set_mode("balanced")
        seen = [run(self.r.chat([{"role": "user", "content": "hi"}])).provider for _ in range(3)]
        self.assertEqual(sorted(seen), ["cerebras", "groq", "openrouter"])      # spreads the load

    def test_daily_limit_skips_provider_and_reports_it(self):
        self.r.set_mode("priority")
        self.r.update_provider(self.g, daily_limit=50)
        self.hub.router.client.routes[0] = ("groq", [ok("g", usage=(40, 30))])   # 70 tokens > limit
        self.assertEqual(run(self.r.chat([{"role": "user", "content": "hi"}])).provider, "groq")  # first call allowed
        res = run(self.r.chat([{"role": "user", "content": "hi"}]))
        self.assertNotEqual(res.provider, "groq")                                # now over its daily limit
        self.assertTrue(any("מגבלת הטוקנים" in a["error"] for a in res.attempts))

    def test_circuit_breaker_pushes_failing_provider_to_the_back(self):
        self.r.set_mode("priority")
        self.r.add_key(self.g, "gsk_key_bbbb2")
        self.r.add_key(self.g, "gsk_key_cccc3")
        self.hub.router.client.routes[0] = ("groq", [R(500, {"error": {"message": "boom"}})])
        res = run(self.r.chat([{"role": "user", "content": "hi"}]))             # 3 keys fail in a row, then fallback
        self.assertNotEqual(res.provider, "groq")
        row = self.hub.db.one("SELECT * FROM providers WHERE name='groq'")
        self.assertGreater(row["breaker_until"], time.time())
        self.hub.db.x("UPDATE api_keys SET cooldown_until=0")                     # keys usable again, breaker still open
        before = len(self.hub.router.client.calls)
        res = run(self.r.chat([{"role": "user", "content": "hi"}]))
        self.assertNotEqual(res.provider, "groq")                                  # others are tried FIRST now
        self.assertEqual([c for c in self.hub.router.client.calls[before:] if "groq" in c["url"]], [])
        p = self.hub.router.list_providers()
        self.assertGreater([x for x in p if x["name"] == "groq"][0]["breaker"], 0)

    def test_usage_tokens_cost_and_latency_recorded(self):
        self.r.set_mode("priority")
        self.r.update_provider(self.g, price_in=2.0, price_out=10.0)
        self.hub.router.client.routes[0] = ("groq", [ok("x", usage=(1000, 500))])
        res = run(self.r.chat([{"role": "user", "content": "hi"}]))
        self.assertEqual((res.tokens_in, res.tokens_out), (1000, 500))
        self.assertAlmostEqual(res.cost, (1000 * 2 + 500 * 10) / 1e6, places=6)
        rep = [x for x in self.r.usage_report() if x["name"] == "groq"][0]
        self.assertEqual((rep["today_calls"], rep["today_tokens"]), (1, 1500))
        self.assertAlmostEqual(rep["today_cost"], 0.007, places=4)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.r.update_provider(self.g, tier="turbo")
        with self.assertRaises(ValueError):
            self.r.update_provider(self.g, price_in=-1)
        with self.assertRaises(ValueError):
            self.r.set_mode("random")


class MigrationTests(unittest.TestCase):
    def test_old_database_is_upgraded_in_place_and_old_backup_restores(self):
        d = tempfile.mkdtemp()
        old = os.path.join(d, "old.db")
        c = sqlite3.connect(old)
        c.executescript("""CREATE TABLE providers(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL,
            type TEXT NOT NULL, base_url TEXT NOT NULL DEFAULT '', model TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 100,
            enabled INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE api_keys(id INTEGER PRIMARY KEY AUTOINCREMENT, provider_id INTEGER NOT NULL, label TEXT NOT NULL DEFAULT '',
            key_enc TEXT NOT NULL, hint TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, cooldown_until REAL NOT NULL DEFAULT 0,
            uses INTEGER NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0, last_used REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '');
            CREATE TABLE files(id INTEGER PRIMARY KEY AUTOINCREMENT, file_unique_id TEXT UNIQUE, file_id TEXT NOT NULL, name TEXT NOT NULL,
            caption TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, mime TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,
            chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, added REAL NOT NULL);
            INSERT INTO providers(name,type,base_url,model,priority) VALUES('groq','openai','https://x/v1','m',20);""")
        c.commit()
        c.close()
        db = DB(old)                                    # opening an OLD file must not crash
        cols = {r["name"] for r in db.q("PRAGMA table_info(providers)")}
        self.assertTrue({"tier", "price_in", "daily_limit", "breaker_until"} <= cols)
        self.assertEqual(db.one("SELECT name, tier FROM providers")["tier"], "balanced")
        fresh = DB(":memory:")
        stats = fresh.restore_from(old)                 # and an OLD backup must restore into the NEW schema
        self.assertEqual(stats["providers"], 1)


# ---------------------------------------------------------------------------- conversations
class ConversationTests(unittest.TestCase):
    def test_full_history_is_kept_beyond_the_context_window(self):
        hub = make_hub([("groq", [ok("תשובה")])])
        hub.router.add_from_preset("groq", "gsk_key_aaaa1")
        hub.s.context_messages = 2
        hub.s.ai_rate_per_min = 0

        async def go():
            for i in range(6):
                await hub.chat(2, f"שאלה {i}")
        run(go())
        self.assertEqual(conversations.count(hub.db, 2), 12)                       # everything kept
        self.assertLessEqual(len(hub.history(2)), 4)                                # AI context stays small
        msgs = conversations.messages(hub.db, 2, 3)
        self.assertEqual(msgs[-1]["role"], "assistant")
        self.assertIn("gsk", hub.db.one("SELECT 'gsk' x")["x"])
        self.assertEqual(len(conversations.messages(hub.db, 2, q="שאלה 3")), 1)
        self.assertEqual(json.loads(conversations.export_json(hub.db, 2))[0]["content"], "שאלה 0")
        self.assertEqual(conversations.forget(hub.db, 2), 12)
        self.assertEqual(conversations.count(hub.db, 2), 0)


# ---------------------------------------------------------------------------- group history
UTC = timezone.utc


def fake_msg(i, text=None, sender=7, name="דנה", action=None):
    return SimpleNamespace(id=i, date=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(hours=i), message=text if text is not None else f"הודעה {i}",
                           sender_id=sender, sender=SimpleNamespace(first_name=name, last_name=None, username=None),
                           reply_to_msg_id=None, action=action, photo=None, video=None, voice=None, audio=None,
                           sticker=None, poll=None, document=None, media=None)


class FloodWaitError(Exception):        # same name as Telethon's, which is what the classifier checks
    def __init__(self, seconds):
        super().__init__(f"A wait of {seconds} seconds is required")
        self.seconds = seconds


class ServerError(Exception):
    pass


class ChannelPrivateError(Exception):
    pass


class FakeTelethon:
    """iter_messages(reverse=True, offset_id=N) yields messages with id > N, oldest first; can fail on schedule."""

    def __init__(self, total, failures=None):
        self.total, self.failures, self.calls = total, dict(failures or {}), []

    async def iter_messages(self, group, reverse=True, offset_id=0, wait_time=None, **kw):
        assert reverse is True
        self.calls.append(offset_id)
        for i in range(offset_id + 1, self.total + 1):
            if i in self.failures:
                exc = self.failures.pop(i)           # fail once at this id, then work
                raise exc
            yield fake_msg(i)


async def no_sleep(_):
    return None


class HistoryTests(unittest.TestCase):
    def scan(self, client, **kw):
        got = []

        async def sink(batch):
            got.extend(batch)
            return len(batch)
        stats, _ = run(fetch_all_group_history(client, "g", sink=sink, batch_size=10, sleep=no_sleep, **kw))
        return stats, got

    def test_full_chronological_scan_from_first_message(self):
        stats, got = self.scan(FakeTelethon(35))
        self.assertEqual([m.id for m in got], list(range(1, 36)))                   # complete, oldest -> newest, no gaps
        self.assertEqual((stats.fetched, stats.stored, stats.first_id, stats.last_id), (35, 35, 1, 35))
        self.assertTrue(stats.first_date < stats.last_date)

    def test_structured_message(self):
        m = normalize_message(fake_msg(5, "שלום"), chat_id=-100)
        d = m.to_dict()
        self.assertEqual((d["id"], d["text"], d["sender_id"], d["sender_name"], d["chat_id"], d["kind"]),
                         (5, "שלום", 7, "דנה", -100, "text"))
        self.assertTrue(d["date"].endswith("+00:00"))
        json.dumps(d)                                                               # JSON-ready for FastAPI
        self.assertEqual(normalize_message(fake_msg(6, "", action=object())).kind, "service")

    def test_floodwait_is_slept_out_and_scan_continues_without_loss_or_duplicates(self):
        slept = []

        async def nap(s):
            slept.append(s)
        client = FakeTelethon(40, {23: FloodWaitError(31), 37: FloodWaitError(5)})
        got = []

        async def sink(b):
            got.extend(b)
        stats, _ = run(fetch_all_group_history(client, "g", sink=sink, batch_size=10, sleep=nap))
        self.assertEqual([m.id for m in got], list(range(1, 41)))                  # nothing lost, nothing doubled
        self.assertEqual(stats.flood_waits, 2)
        self.assertGreaterEqual(slept[0], 32)                                       # waited seconds + 1
        self.assertEqual(client.calls[1], 22)                                       # resumed right after the last SAVED id

    def test_network_errors_retry_then_succeed_and_exhausted_retries_fail_cleanly(self):
        stats, got = self.scan(FakeTelethon(25, {12: ConnectionError("reset"), 18: ServerError("500")}))
        self.assertEqual(len(got), 25)
        self.assertEqual(stats.retries, 2)
        always = FakeTelethon(25)

        async def broken(*a, **k):
            raise ConnectionError("down")
            yield
        always.iter_messages = broken
        with self.assertRaises(HistoryError):
            run(fetch_all_group_history(always, "g", max_retries=2, sleep=no_sleep))

    def test_fatal_error_keeps_progress_and_gives_hebrew_message(self):
        got = []

        async def sink(b):
            got.extend(b)
        client = FakeTelethon(30, {14: ChannelPrivateError("x")})
        with self.assertRaises(HistoryError) as cm:
            run(fetch_all_group_history(client, "g", sink=sink, batch_size=10, sleep=no_sleep))
        self.assertIn("אין לחשבון שלך גישה", str(cm.exception))
        self.assertEqual([m.id for m in got], list(range(1, 14)))                  # what was read before is saved

    def test_resume_and_stop(self):
        stats, got = self.scan(FakeTelethon(30), start_after_id=20)
        self.assertEqual([m.id for m in got], list(range(21, 31)))
        calls = {"n": 0}

        def stop():
            calls["n"] += 1
            return calls["n"] >= 2
        stats, got = self.scan(FakeTelethon(100), should_stop=stop)
        self.assertTrue(stats.stopped)
        self.assertEqual(len(got), 20)

    def test_classifiers(self):
        self.assertEqual(flood_seconds(FloodWaitError(44)), 44)
        self.assertIsNone(flood_seconds(ValueError("x")))
        self.assertTrue(is_transient(ConnectionError()) and is_transient(ServerError()))
        self.assertFalse(is_transient(ChannelPrivateError()))


class StoreAndManagerTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.fake = FakeTelethon(25, {15: FloodWaitError(2)})
        ent = SimpleNamespace(id=555, title="קבוצת בדיקה", username="testgrp", chat_id=-100555)

        class C(FakeTelethon):
            async def connect(s): pass
            async def is_user_authorized(s): return True
            async def get_me(s): return SimpleNamespace(id=9, first_name="אני", last_name=None, username="me")
            async def get_entity(s, ref): return ent

            async def iter_dialogs(s, limit=None):
                yield SimpleNamespace(id=-100555, name="קבוצת בדיקה", is_group=True, is_channel=False)
                yield SimpleNamespace(id=-100777, name="ערוץ", is_group=False, is_channel=True)
                yield SimpleNamespace(id=42, name="צ'אט פרטי", is_group=False, is_channel=False)
        self.client = C(25, {15: FloodWaitError(2)})
        self.hub.tguser = TgUser(self.hub, client_factory=lambda session: self.client)
        self.hub.tguser.set_session("x" * 60)

    def test_session_is_stored_encrypted(self):
        raw = self.hub.db.meta_get("tg_user_session_enc")
        self.assertNotIn("x" * 20, raw)
        self.assertEqual(self.hub.tguser.session_string(), "x" * 60)
        from app.tguser.manager import TgUserError
        with self.assertRaises(TgUserError):
            self.hub.tguser.set_session("short")

    def test_sync_is_complete_incremental_searchable_and_exportable(self):
        async def nap(s): pass
        stats, g = run(self.hub.tguser.sync_group("@testgrp", sleep=nap))
        cid = g["chat_id"]
        self.assertEqual((g["total"], g["complete"], g["last_id"]), (25, 1, 25))
        self.assertEqual(stats.flood_waits, 1)
        self.client.total = 30                                                      # 5 new messages arrive later
        stats2, g2 = run(self.hub.tguser.sync_group("@testgrp", sleep=nap))
        self.assertEqual((stats2.stored, g2["total"], stats2.first_id), (5, 30, 26))   # only the new ones are fetched
        self.assertEqual(len(tgstore.messages(self.hub.db, cid, limit=1000)), 30)
        self.assertEqual(tgstore.messages(self.hub.db, cid, after_id=28)[0]["msg_id"], 29)   # pagination
        self.assertFalse(hasattr(tgstore, "search_all"))                         # 2.40.4: the text search is gone
        self.assertFalse(self.hub.db.one("SELECT 1 FROM sqlite_master WHERE name='tg_messages_fts'"))
        name, data = tgstore.export(self.hub.db, cid, "csv")
        self.assertTrue(data.startswith(b"\xef\xbb\xbf") and "הודעה 3".encode() in data)
        self.assertEqual(json.loads(tgstore.export(self.hub.db, cid, "json")[1])[0]["msg_id"], 1)
        self.assertEqual(tgstore.top_senders(self.hub.db, cid)[0]["n"], 30)
        self.assertEqual(tgstore.forget(self.hub.db, cid), 30)
        self.assertEqual(tgstore.messages(self.hub.db, cid), [])

    def test_sync_job_notifies_admin_with_summary(self):
        async def go():
            j = self.hub.jobs.start_sync(1, "@testgrp")
            await j.task
            return j
        j = run(go())
        self.assertEqual(j.status, "done", j.detail)
        self.assertIn("סנכרון הסתיים", self.hub.tg.sent[-1][1])
        self.assertIn("25", self.hub.tg.sent[-1][1])

    def test_sync_requires_admin_and_session(self):
        with self.assertRaises(JobError):
            self.hub.jobs.start_sync(2, "x")
        hub2 = make_hub()
        with self.assertRaises(JobError):
            hub2.jobs.start_sync(1, "x")

    def test_list_groups_filters_private_chats(self):
        gl = run(self.hub.tguser.list_groups())
        self.assertEqual([g["title"] for g in gl], ["קבוצת בדיקה", "ערוץ"])


# ---------------------------------------------------------------------------- bot: Hebrew buttons + new commands
class BotTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub([("groq", [ok("תשובה")])])
        self.hub.router.add_from_preset("groq", "gsk_key_aaaa1")
        self.bot = Bot(self.hub)

    def msg(self, uid, text, mid=5):
        return {"message": {"message_id": mid, "chat": {"id": uid, "type": "private"}, "from": {"id": uid}, "text": text}}

    def cb(self, uid, data):
        return {"callback_query": {"id": "c", "from": {"id": uid}, "data": data, "message": {"chat": {"id": uid}}}}

    def all_button_labels(self):
        labels = []
        for _chat, _text, kw in self.hub.tg.sent:
            mk = kw.get("reply_markup") or {}
            for row in mk.get("inline_keyboard", []) + mk.get("keyboard", []):
                labels += [b["text"] for b in row]
        return labels

    def test_start_shows_persistent_hebrew_keyboard_and_every_button_is_hebrew(self):
        async def go():
            await self.bot.handle(self.msg(1, "/start"))
            await self.bot.handle(self.msg(1, BTN_ADMIN))
            for d in ("ad:overview", "ad:models", "ad:routing", "ad:usage", "ad:convs", "ad:groups", "ad:selfdev"):
                await self.bot.handle(self.cb(1, d))
            await self.bot.handle(self.msg(1, "/menu"))
            await self.bot.handle(self.msg(1, "/history"))
        run(go())
        import re
        labels = self.all_button_labels()
        self.assertGreater(len(labels), 25)
        for lb in labels:
            self.assertTrue(re.search(r"[\u0590-\u05FF]", lb), f"button without Hebrew: {lb!r}")

    def test_keyboard_buttons_work_without_typing_commands(self):
        async def go():
            await self.bot.handle(self.msg(2, BTN_SEARCH))
            self.assertIn("חיפוש קבצים", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.msg(2, "דוח"))                               # next plain message = the search query
            self.assertIn("לא נמצאו", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.msg(2, BTN_VIDEO))
            self.assertIn("על מה יהיה הסרטון", self.hub.tg.sent[-1][1])
            started = []
            self.hub.jobs.start_video = lambda *a, **k: started.append(a) or SimpleNamespace(id=7)
            await self.bot.handle(self.msg(2, "חלל"))
            self.assertEqual(started[0][1], "חלל")                                 # the job's own live card answers
            await self.bot.handle(self.msg(2, BTN_ADMIN))                           # regular user: no admin screen
            self.assertIn("למנהלים בלבד", self.hub.tg.sent[-1][1])
        run(go())

    def test_history_command_buttons_export_and_forget_with_confirmation(self):
        async def go():
            await self.bot.handle(self.msg(2, "שלום"))
            await self.bot.handle(self.msg(2, "/history"))
            self.assertIn("שלום", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.cb(2, "h:export"))
            self.assertEqual(self.hub.tg.docs[-1][1], "my_chat_history.json")
            await self.bot.handle(self.cb(2, "h:forget"))
            self.assertEqual(conversations.count(self.hub.db, 2), 2)                # not deleted before confirming
            await self.bot.handle(self.cb(2, "h:forgetyes"))
            self.assertEqual(conversations.count(self.hub.db, 2), 0)
        run(go())

    def test_admin_commands_routing_price_limit_tier(self):
        async def go():
            await self.bot.handle(self.msg(1, "/routing cheapest"))
            self.assertEqual(self.hub.router.mode(), "cheapest")
            await self.bot.handle(self.msg(1, "/setprice groq 0.5 1.5"))
            await self.bot.handle(self.msg(1, "/setlimit groq 100000"))
            await self.bot.handle(self.msg(1, "/settier groq חזק"))
            row = self.hub.db.one("SELECT * FROM providers WHERE name='groq'")
            self.assertEqual((row["price_in"], row["price_out"], row["daily_limit"], row["tier"]), (0.5, 1.5, 100000, "strong"))
            await self.bot.handle(self.msg(2, "/routing smart"))                    # non-admin: refused
            self.assertEqual(self.hub.router.mode(), "cheapest")
        run(go())

    def test_addlitellm_connects_gateway_lists_models_and_deletes_the_key_message(self):
        hub = make_hub([("litellm.example.com/v1/models", [R(200, {"data": [{"id": "text-embedding-x"}, {"id": "gpt-6.1-sol"}, {"id": "claude-x"}]})]),
                        ("litellm.example.com", [ok("שלום")])])
        bot = Bot(hub)

        async def go():
            await bot.handle({"message": {"message_id": 9, "chat": {"id": 1, "type": "private"}, "from": {"id": 1},
                                          "text": "/addlitellm https://litellm.example.com sk-litellm-virtual-key"}})
        run(go())
        row = hub.db.one("SELECT * FROM providers WHERE name='litellm'")
        self.assertEqual((row["base_url"], row["model"], row["type"]), ("https://litellm.example.com/v1", "claude-x", "openai"))
        self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 9}), hub.tg.calls)
        self.assertIn("gpt-6.1-sol", hub.tg.sent[-1][1])
        self.assertNotIn("text-embedding-x", hub.tg.sent[-1][1].split("מודלים זמינים:")[1].split("\n")[0].split(", ")[0])
        res = run(hub.router.chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(res.provider, "litellm")
        self.assertTrue(hub.router.client.calls[-1]["url"].endswith("/v1/chat/completions"))

    def test_setsession_is_deleted_and_stored_encrypted(self):
        async def go():
            await self.bot.handle(self.msg(1, "/setsession " + "S" * 80, mid=33))
        run(go())
        self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 33}), self.hub.tg.calls)
        self.assertNotIn("S" * 30, self.hub.db.meta_get("tg_user_session_enc"))


# ---------------------------------------------------------------------------- dashboard / config
class InsightsTests(unittest.TestCase):
    def test_dashboard_flags_real_problems_in_hebrew(self):
        hub = make_hub()
        d = insights.dashboard(hub)
        self.assertEqual(d["insights"][0]["level"], "bad")
        self.assertIn("אין מפתחות AI", d["insights"][0]["text"])
        pid = hub.router.add_from_preset("groq", "gsk_key_aaaa1")
        hub.router.update_provider(pid, daily_limit=100)
        hub.db.x("INSERT INTO usage_daily(day,provider_id,calls,tokens_in,tokens_out,cost) VALUES(?,?,?,?,?,?)",
                 (time.strftime("%Y-%m-%d"), pid, 5, 50, 45, 0))
        texts = " ".join(i["text"] for i in insights.dashboard(hub)["insights"])
        self.assertIn("95%", texts)
        self.assertIn("רק מפתח AI פעיל אחד", texts.replace("יש ", ""))
        out = insights.render_text(insights.dashboard(hub))
        self.assertIn("סקירה כללית", out)


class ConfigTests(unittest.TestCase):
    def test_platform_autodetection(self):
        from app.config import load_settings
        keys = ("PUBLIC_URL", "DATABASE_PATH", "RAILWAY_PUBLIC_DOMAIN", "RAILWAY_VOLUME_MOUNT_PATH", "RENDER_EXTERNAL_URL",
                "TG_SYNC_GROUPS", "TG_USER_SESSION")
        saved = {k: os.environ.pop(k, None) for k in keys}
        try:
            os.environ.update(RAILWAY_PUBLIC_DOMAIN="hub.up.railway.app", RAILWAY_VOLUME_MOUNT_PATH="/data",
                              TG_SYNC_GROUPS="@a, -1001;b")
            s = load_settings()
            self.assertEqual((s.public_url, s.db_path), ("https://hub.up.railway.app", "/data/hub.db"))
            self.assertEqual(s.tg_sync_groups, ["@a", "-1001", "b"])
            os.environ["PUBLIC_URL"] = "https://mine.example.com/"
            self.assertEqual(load_settings().public_url, "https://mine.example.com")
        finally:
            for k in keys:
                os.environ.pop(k, None)
                if saved[k] is not None:
                    os.environ[k] = saved[k]


if __name__ == "__main__":
    unittest.main(verbosity=2)
