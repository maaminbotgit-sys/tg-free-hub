"""Wave 6 part A (2.13.0): users, growth, social, notifications to the admins."""
import asyncio
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import community, features  # noqa: E402
from app.community_web import latest_changes  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = ["invite_links", "download_page", "public_status_page", "changelog_in_app", "feedback_form", "rating_prompt",
        "leaderboard_inviters", "welcome_back_msg", "community_requests_vote", "share_bot_button", "telegram_channel_news",
        "trial_period", "referral_rewards", "watch_together", "friends_recs", "public_lists", "profile_card", "badges",
        "daily_streak", "polls", "group_bot_commands", "quote_of_day", "anonymous_feedback", "notify_new_user",
        "notify_scan_done", "notify_error_burst", "notify_disk_low", "notify_key_exhausted", "notify_user_requests",
        "notify_catalog_changes", "quiet_hours", "notify_digest_mode", "notify_user_job_done", "movie_requests", "my_list"]


def run(c):
    return asyncio.run(c)


def movie(db, title, added=None):
    return db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added) VALUES(?,?,?,?,?,1,?)",
                (f"movie:{title}", "movie", title, 2020, 7.0, added or time.time()))


class CommunityTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.hub._bot_username = "mybot"
        self.cm = self.hub.community
        self.hub.core.reg.set_many([k for k in KEYS if k not in ("quiet_hours", "notify_digest_mode")], "on", 1, with_deps=True)
        self.tg = self.hub.tg

    def texts(self, uid=None):
        return [t for c, t, *_ in self.tg.sent if uid is None or c == uid]

    def test_all_part_a_keys_built(self):
        for k in KEYS[:33]:
            self.assertEqual(self.hub.core.reg.get(k)["build_status"], "built", k)

    def test_new_user_referral_rewards_trial_and_admin_notice(self):
        run(self.cm.on_private(10, {"first_name": "דנה"}, "/start", lambda *a: asyncio.sleep(0)))
        sent = []

        async def send(t, mk=None):
            sent.append(t)
        run(self.cm.on_private(11, {"first_name": "יוסי"}, "/start ref_10", send))
        self.assertEqual(self.cm.user(11)["ref_by"], 10)
        self.assertEqual(self.cm.invited(10), 1)
        self.assertTrue(any("הצטרף לבוט דרך הקישור שלך" in t for t in self.texts(10)))
        self.assertTrue(any("משתמש חדש: יוסי" in t and "דנה" in t for t in self.texts(1)))
        self.assertTrue(any("בשבוע הראשון" in t for t in sent))
        self.assertEqual(self.cm.quota_bonus(10), community.TRIAL_BONUS + community.INVITE_BONUS)
        self.assertEqual(self.cm.leaderboard()[0]["uid"], 10)
        run(self.cm.on_private(12, {}, "/start ref_12", send))      # no self-referral
        self.assertEqual(self.cm.user(12)["ref_by"], 0)

    def test_streak_welcome_back_badges(self):
        self.cm.seen(5)
        y = (features.today())
        self.hub.db.x("UPDATE users SET streak_day=?, streak=6, best_streak=6, last_seen=? WHERE id=5",
                      (self._yesterday(y), time.time() - 31 * 86400))
        sent = []

        async def send(t, mk=None):
            sent.append(t)
        run(self.cm.on_private(5, {}, "hi", send))
        u = self.cm.user(5)
        self.assertEqual((u["streak"], u["best_streak"]), (7, 7))
        self.assertTrue(any("טוב לראות אותך שוב" in t for t in sent))
        self.assertTrue(any("7 ימים ברצף" in t for t in sent))         # the streak badge
        run(self.cm.on_private(5, {}, "hi", send))                      # the same day: no double count
        self.assertEqual(self.cm.user(5)["streak"], 7)

    @staticmethod
    def _yesterday(today):
        from datetime import date, timedelta
        return (date.fromisoformat(today) - timedelta(days=1)).isoformat()

    def test_rating_prompt_once(self):
        self.cm.seen(5)
        self.hub.db.x("UPDATE users SET uses=50, days=5 WHERE id=5")
        marks = []

        async def send(t, mk=None):
            marks.append(mk)
        run(self.cm.on_private(5, {}, "x", send))
        run(self.cm.on_private(5, {}, "x", send))
        self.assertEqual(sum(1 for m in marks if m and "cm:rate:5" in str(m)), 1)

    def test_feedback_anon_and_status(self):
        fid = self.cm.add_feedback(5, "רעיון טוב")
        aid = self.cm.add_feedback(5, "סוד", anon=True)
        rows = {r["id"]: r for r in self.cm.feedback_list()}
        self.assertEqual(rows[aid]["user_id"], None)
        self.assertEqual(rows[aid]["who"], "אנונימי")
        self.cm.feedback_set(fid, "done")
        self.assertEqual([r["id"] for r in self.cm.feedback_list("done")], [fid])
        self.hub.core.reg.set_state("anonymous_feedback", "off", 1, force=True)
        with self.assertRaises(ValueError):
            self.cm.add_feedback(5, "עוד", anon=True)

    def test_request_votes_and_admin_notice(self):
        r = self.hub.movies.personal.request(5, "סרט שאין")
        self.assertFalse(r["exists"])
        self.assertEqual(self.cm.vote_request(6, r["id"]), 1)
        self.assertEqual(self.cm.vote_request(7, r["id"]), 2)
        items = self.cm.open_requests(6)
        self.assertEqual((items[0]["votes"], items[0]["mine"]), (3, True))

    def test_public_list_and_watch_together(self):
        a, b = movie(self.hub.db, "אחד"), movie(self.hub.db, "שניים")
        tok = self.cm.make_public_list(5, "שלי", [a, b, 999])
        d = self.cm.public_list(tok)
        self.assertEqual([c["id"] for c in d["items"]], [a, b])
        self.assertEqual(self.cm.my_public_lists(5)[0]["views"], 1)
        wt = self.cm.watch_invite(5, a)
        self.assertEqual(run(self.cm.watch_join(6, wt)), a)
        self.assertTrue(any("הצטרף לצפייה" in t for t in self.texts(5)))
        self.assertEqual(run(self.cm.watch_go(5, wt)), 1)
        self.assertTrue(any("מתחיל עכשיו" in t for t in self.texts(6)))

    def test_polls_send_and_count(self):
        for u in (5, 6):
            self.cm.seen(u)

        async def call_(method, **p):
            self.tg.calls.append((method, p))
            return {"poll": {"id": f"P{p.get('chat_id')}"}} if method == "sendPoll" else {}
        self.tg.call = call_
        pid = self.cm.poll_create("מה עדיף?", ["סרטים", "סדרות", " "])
        self.assertEqual(run(self.cm.poll_send(pid)), 2)
        self.cm.poll_answer({"poll_id": "P5", "user": {"id": 5}, "option_ids": [1]})
        self.cm.poll_answer({"poll_id": "P6", "user": {"id": 6}, "option_ids": [1]})
        res = self.cm.poll_results()[0]
        self.assertEqual([o["votes"] for o in res["options"]], [0, 2])
        with self.assertRaises(ValueError):
            self.cm.poll_create("רק אחת", ["x"])

    def test_admin_quiet_and_digest(self):
        self.hub.core.reg.set_state("notify_digest_mode", "on", 1)
        run(self.hub.notify_admins("אחת"))
        run(self.hub.notify_admins("שתיים"))
        self.assertEqual(self.texts(1), [])
        self.assertEqual(run(self.cm.flush_admin(force=True)), 2)
        self.assertTrue(any("סיכום התראות (2)" in t and "שתיים" in t for t in self.texts(1)))
        run(self.hub.notify_admins("עם כפתור", [[{"text": "x", "callback_data": "y"}]]))   # buttons are never held
        self.assertTrue(any("עם כפתור" in t for t in self.texts(1)))
        self.assertTrue(community.quiet_now(community.now_il().replace(hour=2)))
        self.assertFalse(community.quiet_now(community.now_il().replace(hour=12)))

    def test_error_burst_and_key_cooldown(self):
        for _ in range(5):
            run(self.cm.error_tick("x"))
        self.assertEqual(sum("שגיאות בדקה" in t for t in self.texts(1)), 1)
        run(self.cm.key_cooldown("groq", 3600, "429"))
        run(self.cm.key_cooldown("groq", 3600, "429"))                   # once per 6 hours
        self.assertEqual(sum("groq" in t for t in self.texts(1)), 1)
        run(self.cm.key_cooldown("gemini", 30, "500"))                   # short waits are not news
        self.assertFalse(any("gemini" in t for t in self.texts(1)))

    def test_daily_summary_quote_and_channel(self):
        movie(self.hub.db, "חדש")
        self.cm.quote_sub(5, True)
        self.hub.db.meta_set("cm:news_channel", "-100123")
        self.hub.db.meta_set("cm:news_ts", str(time.time() - 100))
        import app.community as C
        real = C.now_il
        C.now_il = lambda: real().replace(hour=11)
        try:
            run(self.cm.daily())
        finally:
            C.now_il = real
        self.assertTrue(any("כותרים ב-24 השעות" in t for t in self.texts(1)))
        self.assertTrue(any("הציטוט של היום" in t for t in self.texts(5)))
        self.assertTrue(any("חדש בקטלוג" in t for t in self.texts(-100123)))

    def test_group_movie_command(self):
        movie(self.hub.db, "באטמן")
        m = {"chat": {"id": -50, "type": "group"}, "from": {"id": 9}, "text": "/movie@mybot באטמן", "message_id": 1}
        self.assertTrue(run(self.cm.on_group(m)))
        self.assertTrue(any("נמצאו 1" in t for t in self.texts(-50)))
        self.hub.core.reg.set_state("group_bot_commands", "off", 1, force=True)
        self.assertFalse(run(self.cm.on_group(m)))

    def test_job_done_and_profile(self):
        run(self.cm.job_done(5, "הורדה #3", 120, True))
        run(self.cm.job_done(5, "הורדה #4", 10, True))                  # short: the card is enough
        self.assertEqual(sum("הורדה" in t for t in self.texts(5)), 1)
        self.cm.seen(5)
        p = self.cm.profile(5)
        for k in ("stats", "streak", "badges", "invited", "leaderboard", "quote_sub"):
            self.assertIn(k, p)

    def test_changelog_reader(self):
        from tests._tree import has
        if not has("CHANGELOG_HE.md"):
            self.skipTest("an update from the bot without the guides")
        d = latest_changes()
        self.assertTrue(d["version"][0].isdigit())
        self.assertTrue(d["lines"])

    # ------------------------------------------------------------ HTTP
    def req(self, method, url, user=None, body=None):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        if not hasattr(self, "app"):
            self.app = create_app(self.hub.s)
            self.app.state.hub = self.hub
        return call(self.app, method, url, user=user or {"id": 5, "is_admin": False}, body=body)

    def test_http(self):
        st, me = self.req("GET", "/api/community/me")
        self.assertEqual(st, 200)
        self.assertEqual(me["invite"], "https://t.me/mybot?start=ref_5")
        st, r = self.req("POST", "/api/community/feedback", body={"text": "שלום", "anon": True})
        self.assertEqual(st, 200)
        st, s = self.req("GET", "/api/public/status")
        self.assertEqual((st, s["bot"]), (200, True))
        st, a = self.req("GET", "/api/public/apps")
        self.assertEqual(a["web"][0]["url"], "https://t.me/mybot")
        st, adm = self.req("GET", "/api/admin/community", user={"id": 1, "is_admin": True})
        self.assertEqual(adm["overview"]["feedback_new"], 1)
        self.assertEqual(self.req("POST", "/api/admin/community/settings", user={"id": 1, "is_admin": True},
                                  body={"news_channel": "not a channel!"})[0], 400)
        self.hub.core.reg.set_state("public_status_page", "off", 1, force=True)
        self.assertEqual(self.req("GET", "/api/public/status")[0], 404)


class BotTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.hub._bot_username = "mybot"
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)
        from app.bot import Bot
        self.bot = Bot(self.hub)

    def send(self, uid, text):
        run(self.bot.handle({"update_id": 1, "message": {"message_id": 3, "date": 0, "chat": {"id": uid, "type": "private"},
                                                         "from": {"id": uid, "first_name": "a"}, "text": text}}))

    def test_invite_top_me_quote_anon(self):
        self.send(2, "/invite")
        self.send(2, "/top")
        self.send(2, "/me")
        self.send(2, "/quote")
        self.send(2, "/anon יש באג")
        sent = " ".join(str(c) for c in self.hub.tg.sent + self.hub.tg.calls)
        for want in ("start=ref_2", "מי הביא הכי הרבה", "רצף", "הציטוט של היום", "נשלח בלי השם"):
            self.assertIn(want, sent)

    def test_poll_answer_update_and_admin_poll(self):
        self.send(1, "/poll מה? | א | ב")
        self.assertIn("cm:psend:", str(self.hub.tg.sent + self.hub.tg.calls))
        run(self.bot.handle({"update_id": 2, "poll_answer": {"poll_id": "nope", "user": {"id": 2}, "option_ids": [0]}}))


if __name__ == "__main__":
    unittest.main()
