"""2.5.0: live cards (every 3 seconds), tidy screens, "🧹 ניקוי הצ'אט", the new keyboard and home card, admin topics,
the movies storage channel, songs of your own (storage channel + music groups) and the APK build card."""
import asyncio
import json
import time
import unittest
from types import SimpleNamespace

from tests import _httpx_stub

_httpx_stub.install()

from app import cards as cardlib  # noqa: E402
from app.ai.router import AIRouter  # noqa: E402
from app.bot import Bot  # noqa: E402
from app.cards import Frame, bar, about, clock  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import DB  # noqa: E402
from app.home_ui import KEYBOARD_VERSION, K_DL, K_MORE, fix_rows  # noqa: E402
from app.hub import Hub  # noqa: E402
from app.jobs import Jobs, fraction  # noqa: E402
from app.music.service import song_from_file  # noqa: E402
from app.telegram import TGError  # noqa: E402
from tests.test_core import FakeClient  # noqa: E402
from tests.test_music import FakeHTTP  # noqa: E402


def run(c):
    return asyncio.run(c)


class FakeTG:
    """Message ids, edits and deletions, like Telegram."""

    def __init__(self):
        self.sent, self.calls, self.docs = [], [], []
        self.n = 100
        self.fail_edit: set[int] = set()
        self.client = None

    async def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((chat_id, text, kw, self.n))
        return {"message_id": self.n, "chat": {"id": chat_id}}

    async def call(self, method, **p):
        self.calls.append((method, p))
        if method == "editMessageText" and p["message_id"] in self.fail_edit:
            raise TGError(method, "Bad Request: message to edit not found", 400)
        if method == "getMe":
            return {"id": 999, "username": "hub_bot"}
        if method == "getChatMember":
            return {"status": "administrator", "can_post_messages": True}
        if method in ("copyMessage", "sendAudio", "sendVideo", "sendDocument"):
            self.n += 1
            return {"message_id": self.n, "chat": {"id": p.get("chat_id")},
                    **({"audio": {"file_id": "F-STORE", "file_unique_id": "U-STORE", "file_size": 3_000_000}}
                       if method == "sendAudio" else {})}
        return {}

    async def send_document_bytes(self, chat_id, filename, data, caption="", reply_markup=None):
        self.docs.append((chat_id, filename, data, caption))

    def edits(self, mid=None):
        return [p["text"] for m, p in self.calls if m == "editMessageText" and (mid is None or p["message_id"] == mid)]

    def deleted(self):
        out = []
        for m, p in self.calls:
            if m == "deleteMessages":
                out += p["message_ids"]
            elif m == "deleteMessage":
                out.append(p["message_id"])
        return out


def make(**kw):
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids={2}, secret_key="k" * 20, **kw)
    db = DB(":memory:")
    tg = FakeTG()
    hub = Hub(s, db, tg, AIRouter(db, "k", FakeClient([]), 5))
    hub.jobs = Jobs(hub)
    http = FakeHTTP()
    hub.music._http = http
    hub.music.dz._http = http
    return hub, tg


def msg(uid, text, mid=10, **extra):
    return {"message": {"message_id": mid, "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": "דנה"},
                        "text": text, **extra}}


def cb(uid, data, mid):
    return {"callback_query": {"id": "q", "from": {"id": uid}, "data": data, "message": {"message_id": mid, "chat": {"id": uid}}}}


def buttons(kw) -> list[str]:
    return [b.get("callback_data") or b.get("web_app", {}).get("url", "")
            for row in (kw.get("reply_markup") or {}).get("inline_keyboard", []) for b in row]


# ============================================================================ small helpers
class Helpers(unittest.TestCase):
    def test_progress_from_the_status_line(self):
        self.assertAlmostEqual(fraction("פוסטרים וז'אנרים מ-TMDB: 108/26,745"), 108 / 26745)
        self.assertAlmostEqual(fraction("מוריד… 35MB מתוך 120MB"), 35 / 120)
        self.assertIsNone(fraction("נשלפו 12,400 הודעות (עד 2024-05-03)"))
        self.assertIsNone(fraction("5/0"))
        self.assertEqual(bar(0.3), "▰▰▰▱▱▱▱▱▱▱ 30%")
        self.assertEqual(clock(252), "4:12")
        self.assertEqual(clock(3725), "1:02:05")
        self.assertEqual(about(30), "פחות מדקה")
        self.assertEqual(about(25 * 60), "25 דק׳")
        self.assertIn("שע׳", about(2 * 3600 + 600))

    def test_errors_come_with_a_button_that_fixes_them(self):
        self.assertEqual(fix_rows("חסר חיבור לחשבון הטלגרם שלך", True)[0][0]["callback_data"], "ad:login")
        self.assertEqual(fix_rows("חסר חיבור לחשבון הטלגרם שלך", False)[0][0]["callback_data"], "hp:home")  # not for users
        self.assertEqual(fix_rows("יש לך כבר 3 משימות פעילות", False)[0][0]["callback_data"], "cj:all")


# ============================================================================ screens and live cards
class Screens(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg = make()
        self.c = self.hub.cards

    def test_a_button_press_edits_its_own_screen_and_a_new_screen_replaces_the_old(self):
        async def go():
            cardlib.begin(1)
            first = await self.c.screen(1, "א", [[{"text": "ב", "callback_data": "x"}]])
            cardlib.begin(1, first)                               # the user pressed a button on it
            same = await self.c.screen(1, "ג")
            self.assertEqual(same, first)
            self.assertEqual(self.tg.edits(first), ["ג"])
            cardlib.begin(1)                                      # a typed command: a new screen at the bottom
            new = await self.c.screen(1, "ד")
            self.assertNotEqual(new, first)
            self.assertIn(first, self.tg.deleted())
        run(go())

    def test_two_screens_from_one_action_both_stay(self):
        async def go():
            cardlib.begin(1)
            a = await self.c.screen(1, "1")
            b = await self.c.screen(1, "2")
            self.assertNotIn(a, self.tg.deleted())
            self.assertNotEqual(a, b)
        run(go())

    def test_background_messages_never_replace_the_users_screen(self):
        async def go():
            cardlib.begin(1)
            s = await self.c.screen(1, "המסך")

            async def background():
                return await self.c.screen(1, "הודעה מהרקע")
            await asyncio.create_task(background())
            self.assertNotIn(s, self.tg.deleted())
            self.assertEqual(self.c.kind_of(1, self.tg.n), "msg")
        run(go())

    def test_a_photo_or_a_file_is_never_edited_into_a_screen(self):
        async def go():
            cardlib.begin(1, 55)                                   # 55: not a screen of ours (a poster, a file)
            mid = await self.c.screen(1, "תפריט")
            self.assertNotEqual(mid, 55)
            self.assertEqual(self.tg.edits(55), [])
        run(go())

    def test_live_card_refreshes_until_done_and_skips_identical_text(self):
        async def go():
            state = {"n": 0}

            def render():
                state["n"] += 1
                return Frame(f"⏳ {min(state['n'], 3)}/5", [], state["n"] >= 5)
            mid = await self.c.send(1, "⏳ 0/5", [], kind="card")
            self.c.live(1, mid, render, key="t", every=0.01)
            for _ in range(1500):
                await asyncio.sleep(0.01)
                if (1, mid) not in self.c.loops:
                    break
            texts = self.tg.edits(mid)
            self.assertEqual(texts, ["⏳ 1/5", "⏳ 2/5", "⏳ 3/5"])      # 3/5 again (frames 4, 5) is not re-sent
            self.assertNotIn((1, mid), self.c.loops)
            self.assertIsNone(self.hub.db.one("SELECT * FROM live_cards"))
        cardlib.CHAT_GAP, old = 0, cardlib.CHAT_GAP
        try:
            run(go())
        finally:
            cardlib.CHAT_GAP = old

    def test_a_card_the_user_deleted_stops_refreshing(self):
        async def go():
            mid = await self.c.send(1, "x", [], kind="card")
            self.tg.fail_edit.add(mid)
            n = {"i": 0}

            def render():
                n["i"] += 1
                return Frame(f"{n['i']}", [])
            self.c.live(1, mid, render, every=0.01)
            for _ in range(1500):
                await asyncio.sleep(0.01)
                if (1, mid) not in self.c.loops:
                    break
            self.assertNotIn((1, mid), self.c.loops)
            self.assertLessEqual(n["i"], 4)
        cardlib.CHAT_GAP, old = 0, cardlib.CHAT_GAP
        try:
            run(go())
        finally:
            cardlib.CHAT_GAP = old

    def test_telegram_says_slow_down(self):
        async def go():
            async def busy(method, **p):
                e = TGError(method, "Too Many Requests: retry after 7", 429)
                e.retry_after = 7
                raise e
            self.tg.call = busy
            ok = await self.c.edit(1, 5, "x")
            self.assertTrue(ok)                                   # not a failure: the next round tries again
            self.assertGreater(self.c._pause_until - time.monotonic(), 6)
        run(go())

    def test_clean_keeps_files_answers_and_running_cards(self):
        async def go():
            screen = await self.c.send(1, "תפריט", kind="screen")
            note = await self.c.send(1, "נשמר")
            await self.c.send(1, "תשובה", kind="ai", keep=True)
            self.c._on_sent("sendDocument", {"chat_id": 1}, {"message_id": 900})     # a file the bot sent
            running = await self.c.send(1, "⏳", [], kind="card")
            self.c.loops[(1, running)] = asyncio.get_running_loop().create_future()
            self.c._on_sent("copyMessage", {"chat_id": -100777}, {"message_id": 5})  # a channel: never tracked
            n = await self.c.clean(1)
            gone = self.tg.deleted()
            self.assertEqual(n, 2)
            self.assertCountEqual(gone, [screen, note])
            self.assertIsNone(self.hub.db.one("SELECT * FROM bot_msgs WHERE chat_id=-100777"))
        run(go())

    def test_cards_cut_by_a_restart_say_so(self):
        self.hub.db.x("INSERT INTO live_cards(chat_id,msg_id,title,started) VALUES(1,44,'⏳ סריקת קבוצה · משימה #3',0)")
        self.assertEqual(run(self.c.orphans()), 1)
        self.assertIn("הופסק כי הבוט הופעל מחדש", self.tg.edits(44)[0])
        self.assertIsNone(self.hub.db.one("SELECT * FROM live_cards"))


# ============================================================================ jobs
class JobCards(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg = make()
        self.jobs = self.hub.jobs
        cardlib.CHAT_GAP, self._gap = 0, cardlib.CHAT_GAP
        cardlib.REFRESH, self._ref = 0.01, cardlib.REFRESH

    def tearDown(self):
        cardlib.CHAT_GAP, cardlib.REFRESH = self._gap, self._ref

    async def until(self, job):
        for _ in range(1500):                                   # up to 15 s on a slow server; usually a few ms
            await asyncio.sleep(0.01)
            if not job.active and (job.chat, job.card) not in self.hub.cards.loops:
                return

    def test_a_job_lives_in_one_card_from_start_to_result(self):
        async def go():
            async def body(job, _d):
                for i in (10, 500, 26745):
                    job.detail = f"פוסטרים וז'אנרים מ-TMDB: {i:,}/26,745"
                    await asyncio.sleep(0.03)
                job.result = "✅ 26,745 כותרים עודכנו"
            job = self.jobs._start("catalog", 1, "קטלוג סרטים", body, heavy=False, lane="catalog")
            await self.until(job)
            card = job.card
            self.assertTrue(card)
            texts = self.tg.edits(card)
            self.assertTrue(any("▱" in t and "%" in t for t in texts), texts)              # a progress bar while running
            self.assertGreaterEqual(len(texts), 3, texts)                                # refreshed while it ran
            self.assertIn("הסתיימה", texts[-1])
            self.assertIn("26,745 כותרים", texts[-1])
            self.assertEqual(sum(1 for x in self.tg.sent if x[0] == 1), 1)              # one message, not a stream
            row = self.hub.db.one("SELECT keep FROM bot_msgs WHERE msg_id=?", (card,))
            self.assertEqual(row["keep"], 1)                                             # a result: kept by the cleaning
            self.assertTrue(job.log)
        run(go())

    def test_failed_job_card_offers_log_and_retry(self):
        async def go():
            from app.jobs import JobError
            tries = {"n": 0}

            async def body(job, _d):
                tries["n"] += 1
                for i in range(5):
                    job.detail = f"שלב {i}"
                raise JobError("הקישור לא נתמך")
            job = self.jobs._start("download", 1, "https://x", body, heavy=False)
            await self.until(job)
            kw = self.tg.calls[[i for i, (m, p) in enumerate(self.tg.calls)
                                if m == "editMessageText" and p["message_id"] == job.card][-1]][1]
            datas = [b["callback_data"] for row in kw["reply_markup"]["inline_keyboard"] for b in row]
            self.assertIn(f"cj:log:{job.id}", datas)
            self.assertIn(f"cj:re:{job.id}", datas)
            self.assertIn("הקישור לא נתמך", kw["text"])
            bot = Bot(self.hub)
            await bot.handle(cb(1, f"cj:log:{job.id}", job.card))
            self.assertTrue(self.tg.docs and self.tg.docs[-1][1].startswith("log-download"))
            self.assertIn("שלב 4", self.tg.docs[-1][2].decode())
            await bot.handle(cb(1, f"cj:re:{job.id}", job.card))
            again = max(self.jobs.items.values(), key=lambda j: j.id)
            self.assertNotEqual(again.id, job.id)
            await self.until(again)
            self.assertEqual(tries["n"], 2)
        run(go())

    def test_cancel_from_the_card(self):
        async def go():
            async def body(job, _d):
                job.detail = "נשלפו 100 הודעות"
                await asyncio.sleep(5)
            job = self.jobs._start("sync", 1, "-100123", body, heavy=False, lane="sync")
            await asyncio.sleep(0.05)
            bot = Bot(self.hub)
            await bot.handle(cb(1, f"cj:x:{job.id}", job.card))
            await self.until(job)
            self.assertEqual(job.status, "cancelled")
            self.assertIn("בוטלה", self.tg.edits(job.card)[-1])
        run(go())

    def test_my_jobs_screen_refreshes_and_stops_when_all_are_done(self):
        async def go():
            async def body(job, _d):
                job.detail = "מוריד… 1MB מתוך 4MB"
                await asyncio.sleep(0.15)
            job = self.jobs._start("download", 1, "https://x/a.mp4", body, heavy=False)
            bot = Bot(self.hub)
            await bot.handle(msg(1, "/jobs"))
            screen = self.hub.cards.screens[1]
            self.assertIn((1, screen), self.hub.cards.loops)
            await self.until(job)
            for _ in range(1500):
                await asyncio.sleep(0.01)
                if (1, screen) not in self.hub.cards.loops:
                    break
            self.assertNotIn((1, screen), self.hub.cards.loops)
            self.assertIn("✅", self.tg.edits(screen)[-1])
            self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 10}), self.tg.calls)   # the typed /jobs
        run(go())

    def test_a_scan_asked_for_again_moves_its_card_to_the_bottom(self):
        async def go():
            async def body(job, _d):
                await asyncio.sleep(0.3)
            job = self.jobs._start("sync", 1, "-100123", body, heavy=False, lane="sync")
            await asyncio.sleep(0.03)
            old = job.card
            await self.jobs.bump(job)
            self.assertNotEqual(job.card, old)
            self.assertIn(old, self.tg.deleted())
            await self.until(job)
        run(go())


# ============================================================================ keyboard, home, help, admin topics
class FrontDoor(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg = make(public_url="https://bot.example.com")
        self.bot = Bot(self.hub)

    def test_start_gives_the_short_keyboard_and_one_home_card(self):
        run(self.bot.handle(msg(2, "/start")))
        kb = [b["text"] for row in self.tg.sent[0][2]["reply_markup"]["keyboard"] for b in row]
        self.assertEqual(kb, ["📋 המשימות שלי", K_MORE])                       # 2.50.0: the rest is in ⋯ עוד
        self.assertIn("דנה", self.tg.sent[0][1])
        home = self.tg.sent[-1]
        self.assertIn("מסך הבית", home[1])
        datas = buttons(home[2])
        self.assertIn("https://bot.example.com/movies.html", datas)
        self.assertIn("hm:more", datas)
        self.assertNotIn("hm:admin", datas)
        run(self.bot.handle(msg(1, "/start", mid=11)))
        self.assertIn(K_MORE, json.dumps(self.tg.sent[-2][2], ensure_ascii=False))
        self.assertIn("⚙️ ניהול", json.dumps(self.tg.sent[-2][2], ensure_ascii=False))
        self.assertIn("hm:admin", buttons(self.tg.sent[-1][2]))

    def test_old_keyboard_users_get_the_new_one_once(self):
        run(self.bot.handle(msg(2, "📋 המשימות שלי")))
        self.assertTrue(any("המקלדת התחדשה" in x[1] for x in self.tg.sent))
        n = len(self.tg.sent)
        run(self.bot.handle(msg(2, "📋 המשימות שלי", mid=12)))
        self.assertFalse(any("המקלדת התחדשה" in x[1] for x in self.tg.sent[n:]))

    def test_more_and_help_navigate_in_place(self):
        run(self.bot.handle(msg(2, K_MORE)))
        screen = self.tg.sent[-1]
        self.assertIn("cj:clean", buttons(screen[2]))
        run(self.bot.handle(cb(2, "hp:home", screen[3])))
        self.assertIn("בחרו נושא", self.tg.edits(screen[3])[-1])
        run(self.bot.handle(cb(2, "hp:dl", screen[3])))
        self.assertIn("/dlprefs", self.tg.edits(screen[3])[-1])
        run(self.bot.handle(cb(2, "hp:admin", screen[3])))                     # users do not see the admin topic
        self.assertIn("בחרו נושא", self.tg.edits(screen[3])[-1])

    def test_errors_are_one_sentence_with_a_fix(self):
        run(self.bot.handle(msg(1, "/syncgroup @group")))
        last = self.tg.sent[-1]
        self.assertTrue(last[1].startswith("❌"))
        self.assertIn("ad:login", buttons(last[2]))

    def test_admin_screen_is_five_topics_and_back_returns_to_the_topic(self):
        self.hub.db.meta_set("kb:1", KEYBOARD_VERSION)                         # already has the new keyboard
        run(self.bot.handle(msg(1, "⚙️ ניהול")))
        home = self.tg.sent[-1]
        self.assertEqual([d for d in buttons(home[2]) if d.startswith("ad:t:")],
                         ["ad:t:content", "ad:t:build", "ad:t:ai", "ad:t:people", "ad:t:system"])
        run(self.bot.handle(cb(1, "ad:t:system", home[3])))
        run(self.bot.handle(cb(1, "ad:logs", home[3])))
        run(self.bot.handle(cb(1, "ad:back", home[3])))
        self.assertIn("מערכת ותקלות", self.tg.edits(home[3])[-1])
        self.assertEqual(sum(1 for x in self.tg.sent if x[0] == 1), 1)        # all of it in one message

    def test_download_button_shows_the_defaults_and_waits_for_a_link(self):
        run(self.bot.handle(msg(1, K_DL)))
        self.assertIn("720p", self.tg.sent[-1][1])
        self.assertEqual(self.bot.pending.get(1), "download")
        self.assertIn("dp:open", buttons(self.tg.sent[-1][2]))


# ============================================================================ storage channels
class MovieStore(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg = make()
        self.mv = self.hub.movies
        self.bot = Bot(self.hub)

    def test_bot_added_to_a_channel_asks_movies_or_songs(self):
        upd = {"my_chat_member": {"chat": {"id": -100900, "type": "channel", "title": "מחסן סרטים"}, "from": {"id": 1},
                                  "new_chat_member": {"status": "administrator", "can_post_messages": True}}}
        run(self.bot.handle(upd))
        self.assertIn("sc:mv:-100900", buttons(self.tg.sent[-1][2]))
        run(self.bot.handle(cb(1, "sc:mv:-100900", self.tg.sent[-1][3])))
        self.assertEqual(self.mv.store()["id"], -100900)
        run(self.bot.handle({"my_chat_member": {**upd["my_chat_member"], "new_chat_member": {"status": "left"}}}))
        self.assertIsNone(self.mv.store())

    def test_first_send_keeps_a_copy_and_later_sends_come_from_the_channel(self):
        self.mv.set_store(-100900, "מחסן")
        fid = self.hub.db.x("INSERT INTO files(file_unique_id,file_id,name,size,kind,chat_id,message_id,added) "
                            "VALUES('u1','f1','Inception.2010.1080p.mkv',2000000000,'video',1,77,0)")
        self.hub.db.x("INSERT INTO movies(key,type,title,year) VALUES('movie:inception:2010','movie','התחלה',2010)")
        mid = self.hub.db.one("SELECT id FROM movies")["id"]
        sid = self.hub.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,file_row,name,quality) "
                            "VALUES(?,?,?,?,?,?,?,?)", (mid, "f:1", "lib", 1, 77, fid, "Inception.2010.1080p.mkv", "1080p"))

        async def go():
            await self.mv.send(sid, 2)
            for _ in range(1500):
                await asyncio.sleep(0.01)
                if self.hub.db.one("SELECT chat_id FROM files WHERE id=?", (fid,))["chat_id"] == -100900:
                    break
        run(go())
        copies = [p for m, p in self.tg.calls if m == "copyMessage" and p["chat_id"] == -100900]
        self.assertEqual(len(copies), 1)
        self.assertIn("התחלה (2010)", copies[0]["caption"])
        self.assertTrue(copies[0]["disable_notification"])
        row = self.hub.db.one("SELECT chat_id FROM files WHERE id=?", (fid,))
        self.assertEqual(row["chat_id"], -100900)
        self.tg.calls.clear()
        run(self.mv.send(sid, 2))
        sends = [p for m, p in self.tg.calls if m == "copyMessage"]
        self.assertEqual(sends[0]["from_chat_id"], -100900)                    # sent from the channel now
        self.assertFalse(any(p["chat_id"] == -100900 for p in sends))           # and not copied again

    def test_videos_posted_to_the_channel_join_the_library(self):
        self.mv.set_store(-100900, "מחסן")
        post = {"message_id": 5, "chat": {"id": -100900, "type": "channel"},
                "video": {"file_id": "v", "file_unique_id": "uv", "file_size": 900_000_000, "file_name": "Dune.2021.720p.mp4",
                          "mime_type": "video/mp4", "duration": 9000}}
        run(self.bot.handle({"channel_post": post}))
        self.assertTrue(self.hub.db.one("SELECT 1 FROM files WHERE file_unique_id='uv'"))
        self.mv.build()
        self.assertTrue(self.hub.db.one("SELECT 1 FROM movies WHERE title_en LIKE '%Dune%' OR title LIKE '%Dune%'"))


class OwnSongs(unittest.TestCase):
    def setUp(self):
        self.hub, self.tg = make()
        self.m = self.hub.music
        self.m.set_store(-100555, "מחסן שירים")
        self.bot = Bot(self.hub)

    def test_only_real_songs(self):
        self.assertEqual(song_from_file("Shape of You", "Ed Sheeran", 233)["artist"], "Ed Sheeran")
        self.assertEqual(song_from_file("", "", 200, "Omer Adam - Tel Aviv.mp3")["title"], "Tel Aviv")
        self.assertIsNone(song_from_file("שיעור בגמרא", "הרב", 2400))              # too long
        self.assertIsNone(song_from_file("הקלטה של השיחה", "דני", 300))           # a recording
        self.assertIsNone(song_from_file("", "", 180, "audio_2024-05-01.ogg"))       # no song name
        self.assertIsNone(song_from_file("track 3", "x", 180))
        self.assertIsNone(song_from_file("Song", "Artist", 0))

    def test_a_song_posted_to_the_storage_channel_joins_the_library_once(self):
        post = {"message_id": 8, "chat": {"id": -100555, "type": "channel"},
                "audio": {"file_id": "A1", "file_unique_id": "UA1", "duration": 200, "title": "Blinding Lights",
                          "performer": "The Weeknd", "file_name": "bl.m4a", "mime_type": "audio/mp4", "file_size": 3_000_000}}
        run(self.bot.handle({"channel_post": post}))
        r = self.hub.db.one("SELECT * FROM music_tracks WHERE file_unique_id='UA1'")
        self.assertEqual((r["status"], r["src"], r["chat_id"], r["message_id"]), ("ready", "store", -100555, 8))
        run(self.bot.handle({"channel_post": {**post, "message_id": 9}}))              # the same file again
        self.assertEqual(self.hub.db.one("SELECT COUNT(*) c FROM music_tracks")["c"], 1)
        voice = {"message_id": 10, "chat": {"id": -100555, "type": "channel"}, "voice": {"file_id": "v", "duration": 20}}
        run(self.bot.handle({"channel_post": voice}))
        self.assertEqual(self.hub.db.one("SELECT COUNT(*) c FROM music_tracks")["c"], 1)

    def test_music_group_import_then_play_brings_the_song_through_the_bridge(self):
        found = [{"msg_id": 31, "title": "Tel Aviv", "performer": "Omer Adam", "duration": 210, "name": "", "size": 4_000_000},
                 {"msg_id": 32, "title": "שיעור", "performer": "הרב", "duration": 3600, "name": "", "size": 1},
                 {"msg_id": 33, "title": "", "performer": "", "duration": 200, "name": "Eden Ben Zaken - Shamaim.mp3",
                  "size": 3_000_000}]
        tgu = self.hub.tguser

        async def scan(chat_id, progress=None):
            return list(found)
        bridged = []

        async def bridge(chat_id, msg_id, tag):
            bridged.append((chat_id, msg_id, tag))
            # the admin's account sends it to the bot, with the tag
            await self.bot.handle(msg(1, "", mid=70, caption=tag, audio={"file_id": "GRP", "file_unique_id": "UG",
                                                                       "duration": 210, "file_name": "x.mp3"}))
            return 555
        tgu.scan_music, tgu.bridge = scan, bridge
        tgu.configured = lambda: True

        async def hide(_m):
            pass
        tgu.hide_own = hide
        self.hub.core.reg.set_state("music_accuracy", "off", 1)      # 2.32.0: Deezer checks have tests of their own
        res = run(self.m.import_group(-100777))
        self.assertEqual((res["added"], res["skipped"]), (2, 1))
        self.assertIn(-100777, self.m.music_groups())
        r = self.hub.db.one("SELECT * FROM music_tracks WHERE src='grp:-100777:31'")
        self.assertEqual(r["status"], "new")

        async def play():
            await self.m.ensure(2, r["id"])
            for _ in range(1500):
                await asyncio.sleep(0.01)
                if self.m.row(r["id"])["status"] != "fetching":
                    break
        run(play())
        self.assertEqual(bridged[0][:2], (-100777, 31))
        done = self.m.row(r["id"])
        self.assertEqual((done["status"], done["file_id"], done["chat_id"]), ("ready", "F-STORE", -100555))
        self.assertIn(("deleteMessage", {"chat_id": 1, "message_id": 70}), self.tg.calls)   # the bridge message is tidied
        self.assertEqual(self.hub.db.one("SELECT fetches FROM music_usage WHERE user_id=2") if self.hub.db.one(
            "SELECT 1 FROM music_usage WHERE user_id=2") else None, None)                    # no YouTube quota used
        run(self.m.import_group(-100777))                                                   # nothing new the 2nd time
        self.assertEqual(self.hub.db.one("SELECT COUNT(*) c FROM music_tracks")["c"], 2)


# ============================================================================ the APK build card
class BuildCard(unittest.TestCase):
    def test_steps_then_result(self):
        hub, tg = make()
        bot = Bot(hub)
        db = hub.db
        aid = db.x("INSERT INTO apk_apps(user_id,name,slug,repo,package,mode,url,version,build,created,updated) "
                   "VALUES(1,'סרטים ומוזיקה','movies','o/apk-movies','com.x.movies','url','https://x',"
                   "'1.0.0',1,0,0)")
        bid = db.x("INSERT INTO apk_builds(app_id,version,code,kind,request_id,status,created,run_id) "
                   "VALUES(?,?,?,?,?,?,?,?)", (aid, "1.0.1", 2, "rebuild", "r1", "running", time.time() - 200, 9))

        async def steps(uid, b):
            return [{"name": "הורדת הקוד", "status": "completed", "conclusion": "success"},
                    {"name": "יצירת פרויקט האנדרואיד", "status": "completed", "conclusion": "success"},
                    {"name": "בניית האפליקציה", "status": "in_progress", "conclusion": ""},
                    {"name": "פרסום הגרסה", "status": "queued", "conclusion": ""}]
        hub.apk.live_steps = steps
        fr = run(bot.apk_ui.build_frame(bid))
        self.assertFalse(fr.done)
        self.assertIn("⏳ בניית האפליקציה", fr.text)
        self.assertIn("50%", fr.text)
        db.x("UPDATE apk_builds SET status='ok', finished=? WHERE id=?", (time.time(), bid))
        fr = run(bot.apk_ui.build_frame(bid))
        self.assertTrue(fr.done)
        self.assertIn("מוכנה", fr.text)
        db.x("UPDATE apk_builds SET status='failed', error='מפתח החתימה בריפו חסר.' WHERE id=?", (bid,))
        fr = run(bot.apk_ui.build_frame(bid))
        self.assertIn("נכשלה", fr.text)
        self.assertIn(f"ak:fix:{bid}", [b["callback_data"] for row in fr.rows for b in row])


class TelegramHook(unittest.TestCase):
    def test_every_message_the_bot_sends_is_remembered_for_cleaning(self):
        from app.telegram import TG

        class Client:
            async def post(self, url, json=None, timeout=None):
                return SimpleNamespace(json=lambda: {"ok": True, "result": {"message_id": 321, "chat": {"id": 7}}})
        tg = TG("1:T", Client())
        seen = []
        tg.on_sent = lambda m, p, r: seen.append((m, p["chat_id"], r["message_id"]))
        run(tg.call("sendVideo", chat_id=7, video="x"))
        run(tg.call("getMe"))
        self.assertEqual(seen, [("sendVideo", 7, 321)])


if __name__ == "__main__":
    unittest.main()
