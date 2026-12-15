"""Wave 6 part D (2.16.0): users and profiles, notifications and communication."""
import asyncio
import json
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _fastapi_stub, _httpx_stub  # noqa: E402

_httpx_stub.install()
_fastapi_stub.install()
from app import security  # noqa: E402
from app.account import PROFILE  # noqa: E402
from app.notifs import parse_when  # noqa: E402
from tests._fastapi_stub import call  # noqa: E402
from tests.test_features import make_hub  # noqa: E402

KEYS = ["multi_profiles", "profile_avatar", "profile_pin", "prefs_cloud_sync", "display_name", "membership_status", "quota_meter",
        "activity_feed", "export_my_lists", "import_lists", "delete_account", "link_devices", "logout_all", "genre_prefs",
        "content_lang_pref", "user_quiet_hours", "sync_tg_profile", "whoami_card", "notif_center", "unread_badge", "notif_types",
        "daily_digest_user", "resume_reminder", "bot_scheduled_msgs", "notif_quick_actions", "snooze_notifs",
        "request_fulfilled_alert", "system_msgs_he", "support_ticket", "faq_section", "report_problem", "support_autoreply"]


def run(c):
    return asyncio.run(c)


def movie(db, title, type_="movie", flags=""):
    return db.x("INSERT INTO movies(key,type,title,year,rating,n_sources,added,flags) VALUES(?,?,?,?,?,1,?,?)",
                (f"{type_}:{title}", type_, title, 2020, 7.0, time.time(), flags))


class AccountTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.a, self.n = self.hub.account, self.hub.notifs
        self.hub.core.reg.set_many(KEYS + ["kids_mode", "kids_age_groups", "my_list", "movie_requests"], "on", 1, with_deps=True)
        self.hub.community.seen(5, {"first_name": "דנה"})
        PROFILE.set(None)

    def test_tokens_old_and_new_and_logout_all(self):
        t = security.make_token("k", 5)
        uid, iat = security.read_token_full("k", t)
        self.assertEqual(uid, 5)
        self.assertGreater(iat, 0)
        old = "5.%d" % (time.time() + 99)
        import hashlib
        import hmac
        old += "." + hmac.new(b"k", old.encode(), hashlib.sha256).hexdigest()[:32]
        self.assertEqual(security.read_token("k", old), 5)                     # tokens from before still work
        self.assertTrue(self.a.token_ok(5, iat))
        self.a.logout_all(5)
        self.assertFalse(self.a.token_ok(5, iat))
        self.assertFalse(self.a.token_ok(5, 0))

    def test_profiles_pin_and_kids_filter(self):
        kid = self.a.add_profile(5, "נועה", "🦊", "5-8")
        adult = self.a.add_profile(5, "אבא")
        self.a.edit_profile(5, adult, pin="1234")
        with self.assertRaises(ValueError):
            self.a.enter(5, adult, "0000")
        hdr = self.a.enter(5, adult, "1234")
        self.assertTrue(self.a.bind(5, hdr))
        self.assertIsNone(self.a.bind(5, f"{adult}.forged"))
        self.assertIsNone(self.a.bind(6, hdr))                                  # someone else's profile
        p = self.hub.movies.personal
        self.a.bind(5, self.a.enter(5, kid))
        self.assertEqual(p.kids_max_age(5), 8)
        self.a.bind(5, hdr)
        self.assertIsNone(p.kids_max_age(5))
        PROFILE.set(None)
        with self.assertRaises(ValueError):
            self.a.delete_profile(5, adult, "9")
        self.a.delete_profile(5, adult, "1234")
        self.assertEqual([x["name"] for x in self.a.profiles(5)], ["נועה"])

    def test_name_avatar_gender_texts(self):
        with self.assertRaises(ValueError):
            self.a.set_name(5, "http://spam.me")
        self.a.set_name(5, "דנה הכוכבת")
        self.assertEqual(self.hub.community.display(5), "דנה הכוכבת")
        self.a.set_avatar(5, "🦊")
        self.assertEqual(self.a.he(5, "{תקבל|תקבלי} הודעה"), "תקבל/י הודעה")
        self.a.set_gender(5, "f")
        self.assertEqual(self.a.he(5, "{תקבל|תקבלי} הודעה"), "תקבלי הודעה")

    def test_quota_membership_activity(self):
        self.hub.core.reg.set_state("daily_dl_limit", "on", 1)
        self.hub.db.meta_set(f"dlcount:5:{__import__('app').features.today()}", "2")
        q = self.a.quota(5)
        self.assertEqual(q["downloads"]["used"], 2)
        self.assertEqual(self.a.membership(5)["plan"], "רגיל")
        self.a.set_plan(5, "פרימיום", 30)
        self.assertEqual(self.a.membership(5)["plan"], "פרימיום")
        self.hub.community.add_feedback(5, "x") if False else None
        self.hub.movies.personal.request(5, "סרט שחסר")
        self.assertEqual(self.a.activity(5)[0]["icon"], "🙋")

    def test_export_import_lang_genres_quiet(self):
        a, b = movie(self.hub.db, "באטמן"), movie(self.hub.db, "פרוזן")
        self.hub.movies.personal.mark(5, a, "list", True)
        name, data = self.a.export_lists(5)
        self.assertEqual(json.loads(data)["my_list"][0]["title"], "באטמן")
        name, data = self.a.export_lists(5, "csv")
        self.assertIn("באטמן", data.decode("utf-8"))
        r = self.a.import_lists(6, "title\nפרוזן\nסרט שלא קיים\n")
        self.assertEqual((r["added"], r["missing"]), (1, ["סרט שלא קיים"]))
        r = self.a.import_lists(7, json.dumps({"my_list": [{"title": "באטמן"}]}))
        self.assertEqual(r["added"], 1)
        self.assertEqual(self.a.set_genres(5, [28, "12", "x"]), [28, 12])
        self.a.set_lang(5, "dub")
        self.hub.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,size,flags) VALUES(?,?,?,?,?,?,?)", (b, "r1", "lib", 1, 1, 5, ""))
        self.hub.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,size,flags) VALUES(?,?,?,?,?,?,?)", (b, "r2", "lib", 1, 2, 3, "dub"))
        it = self.a.sort_sources(5, self.hub.movies.item(b))
        self.assertEqual(it["sources"][0]["id"], self.hub.db.one("SELECT id FROM movie_sources WHERE ref='r2'")["id"])
        self.assertEqual(self.a.set_quiet(5, 22, 7), "22-7")
        from app.community import now_il
        self.assertTrue(self.a.in_quiet(5, now_il().replace(hour=23)))
        self.assertFalse(self.a.in_quiet(5, now_il().replace(hour=12)))

    def test_link_code_and_prefs_sync(self):
        c = self.a.link_code(5)["code"]
        self.assertEqual(self.a.redeem(c), 5)
        with self.assertRaises(ValueError):
            self.a.redeem(c)                                                       # once
        self.a.prefs_put(5, {"ux_design": {"accent": "blue"}, "junk": {"x": 1}}, 100)
        self.assertEqual(self.a.prefs_get(5)["data"], {"ux_design": {"accent": "blue"}})
        self.a.prefs_put(5, {"ux_design": {"accent": "pink"}}, 50)               # an older device loses
        self.assertEqual(self.a.prefs_get(5)["data"]["ux_design"]["accent"], "blue")

    def test_delete_account(self):
        a = movie(self.hub.db, "באטמן")
        self.hub.movies.personal.mark(5, a, "list", True)
        self.hub.db.meta_set("dnd:5", "1")
        self.hub.db.meta_set("dnd:15", "1")
        r = self.a.delete_account(5)
        self.assertGreater(r["deleted"], 2)
        self.assertIsNone(self.hub.db.one("SELECT 1 FROM user_marks WHERE user_id=5"))
        self.assertIsNone(self.hub.db.one("SELECT 1 FROM users WHERE id=5"))
        self.assertEqual(self.hub.db.meta_get("dnd:15", ""), "1")                   # another user's data stays
        with self.assertRaises(ValueError):
            self.a.delete_account(1)                                                 # an admin


class NotifTests(unittest.TestCase):
    def setUp(self):
        _fastapi_stub.install()
        self.hub = make_hub()
        self.n = self.hub.notifs
        self.hub.core.reg.set_many(KEYS + ["movie_requests"], "on", 1, with_deps=True)
        self.hub.community.seen(5)
        self.tg = self.hub.tg

    def sent(self, uid):
        return [(t, kw) for c, t, kw in [(x[0], x[1], x[2] if len(x) > 2 else {}) for x in self.tg.sent] if c == uid]

    def test_center_types_snooze_quick(self):
        self.assertTrue(run(self.n.send(5, "requests", "🎉 נכנס", link="mv_7")))
        kb = self.sent(5)[-1][1]["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(kb[0]["callback_data"], "mv:7")
        self.assertTrue(kb[1]["callback_data"].startswith("nt:later:"))
        self.assertEqual(self.n.unread(5), 1)
        self.n.set_types(5, ["requests"])
        self.assertFalse(run(self.n.send(5, "requests", "שוב")))
        self.n.snooze(5, 24)
        self.assertFalse(run(self.n.send(5, "episodes", "פרק")))
        self.assertEqual(self.n.unread(5), 2)                                       # kept in the center while muted
        self.n.mark_read(5)
        self.assertEqual(self.n.unread(5), 0)

    def test_later_reminder(self):
        run(self.n.send(5, "episodes", "📺 פרק חדש", link="mv_3"))
        nid = self.n.items(5)[0]["id"]
        self.n.later(5, nid, hours=-1)
        self.assertEqual(run(self.n.send_due_reminders()), 1)
        self.assertIn("תזכורת", self.sent(5)[-1][0])

    def test_scheduled(self):
        self.hub.community.seen(6)
        sid = self.n.schedule("שלום לכולם", time.time() - 1)
        self.assertEqual(run(self.n.send_scheduled()), 2)
        self.assertEqual(self.n.scheduled()[0]["id"], sid)
        self.assertEqual(run(self.n.send_scheduled()), 0)
        self.assertAlmostEqual(parse_when("+2h"), time.time() + 7200, delta=5)
        with self.assertRaises(ValueError):
            parse_when("מחר")

    def test_tickets_autoreply_and_reply(self):
        r = run(self.n.open_ticket(5, "למה לא הגיע לי קובץ של סרט?"))
        self.assertTrue(r["auto"])
        self.assertTrue(any("פנייה" in t for t in [x[1] for x in self.tg.sent if x[0] == 1]))
        run(self.n.reply(r["id"], "בדקתי, נשלח שוב", True))
        self.assertIn("תשובה לפנייה", self.sent(5)[-1][0])
        th = self.n.thread(r["id"], 5)
        self.assertEqual([m["from_admin"] for m in th["messages"]], [0, 2, 1])
        with self.assertRaises(ValueError):
            self.n.thread(r["id"], 6)
        b = run(self.n.open_ticket(5, "קורס בכניסה", "bug", {"ua": "x", "errors": "TypeError"}))
        self.assertEqual(self.n.tickets(5)[0]["id"], b["id"])

    def test_resume_candidates(self):
        s = movie(self.hub.db, "סדרה", "series")
        ids = [self.hub.db.x("INSERT INTO movie_sources(movie_id,ref,src,chat_id,msg_id,season,episode,size) VALUES(?,?,?,?,?,1,?,1)", (s, f"e{e}", "lib", 1, e, e))
               for e in (1, 2)]
        self.hub.db.x("INSERT INTO sent_log(user_id,movie_id,source_id,season,episode,ts) VALUES(5,?,?,1,1,?)", (s, ids[0], time.time() - 5 * 86400))
        c = self.n.resume_candidates()
        self.assertEqual((c[0][0], c[0][1], c[0][3]), (5, s, "עונה 1 פרק 2"))

    def test_http(self):
        import fastapi
        if not getattr(fastapi, "__stub__", False):
            self.skipTest("real FastAPI")
        from app.main import create_app
        app = create_app(self.hub.s)
        app.state.hub = self.hub
        u = {"id": 5, "is_admin": False}
        st, acc = call(app, "GET", "/api/account", user=u)
        self.assertEqual(st, 200)
        for k in ("profiles", "membership", "quota", "notif_types", "whoami", "unread"):
            self.assertIn(k, acc)
        self.assertEqual(call(app, "POST", "/api/account/name", user=u, body={"value": "שם"})[0], 200)
        st, r = call(app, "POST", "/api/account/link-code", user=u)
        st, tok = call(app, "POST", "/api/auth/code", body={"code": r["code"]})
        self.assertEqual(st, 200, tok)
        self.assertEqual(security.read_token(self.hub.s.secret_key, tok["token"]), 5)
        self.assertEqual(call(app, "POST", "/api/account/delete", user=u, body={"confirm": "x"})[0], 400)
        st, sp = call(app, "GET", "/api/support", user=u)
        self.assertTrue(sp["faq"])
        st, ex = call(app, "GET", "/api/account/export?fmt=csv", user=u)
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
