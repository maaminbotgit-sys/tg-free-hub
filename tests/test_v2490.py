"""2.49.0: each file in the storage carries its group's own caption (links and @usernames out, hidden links as plain
words), the files already there get it too (orig_recap, edited by whoever sent them), ⏸ stops sending to the storage,
and the storage crew: helper bots made through BotFather and the whole storage rebuilt with them."""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app import features  # noqa: E402
from tests.test_v234 import Fast, add_title, hub_with_vault  # noqa: E402


def run(c):
    return asyncio.run(c)


def say_text(db, chat, msg, text):
    db.x("INSERT OR REPLACE INTO tg_messages(chat_id,msg_id,ts,date,text,kind) VALUES(?,?,?,?,?,?)",
         (chat, msg, time.time(), "2026-12-27", text, "video"))


class Base(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.hub = hub_with_vault()
        self.db, self.vp, self.vc = self.hub.db, self.hub.vault_posts, self.hub.vault_copy


# ================================================================================================ the original caption
class CaptionTests(Base):
    def src(self, text):
        mid, sids = add_title(self.db, "הבנים והבנות", "series", ((1, 3),))
        s = dict(self.db.one("SELECT * FROM movie_sources WHERE id=?", (sids[0],)))
        if text is not None:
            say_text(self.db, s["chat_id"], s["msg_id"], text)
        return s, dict(self.db.one("SELECT * FROM movies WHERE id=?", (mid,)))

    def test_the_groups_words_without_links(self):
        s, m = self.src("הבנים והבנות ע1 פ3 720p\nערוץ: @SdarotChannel\nhttps://t.me/sdarot_tv\n⬇️ להצטרפות t.me/+AbCdEf")
        cap = self.vp.file_caption(s, m)
        self.assertEqual(cap, "הבנים והבנות ע1 פ3 720p\nערוץ\n⬇️ להצטרפות")       # the words stay, the links go
        self.assertNotIn("t.me", cap)

    def test_no_caption_in_the_group_keeps_the_uniform_one(self):
        s, m = self.src(None)
        cap = self.vp.file_caption(s, m)
        self.assertTrue(cap.startswith("הבנים והבנות (2010)"))
        self.assertIn("S01E03", cap)

    def test_kept_caption_after_the_message_row_went(self):
        s, m = self.src(None)
        self.db.x("INSERT INTO src_keep(chat_id,msg_id,cap) VALUES(?,?,?)", (s["chat_id"], s["msg_id"], "פרק 3 · www.site.com"))
        self.assertEqual(self.vp.file_caption(s, m), "פרק 3")

    def test_switch_off(self):
        s, m = self.src("כיתוב מקורי")
        with mock.patch.object(features, "on", side_effect=lambda k: False if k == "orig_captions" else True):
            self.assertIn("S01E03", self.vp.file_caption(s, m))

    def test_the_copy_carries_it(self):
        s, m = self.src("הבנים והבנות פרק 3 https://x.y/z")
        self.db.x("UPDATE movie_sources SET file_row=(SELECT id FROM files LIMIT 1)")
        s = dict(self.db.one("SELECT * FROM movie_sources WHERE id=?", (s["id"],)))
        t = self.vp.target("v")
        run(self.vp._copy_file(t, s, 0, 0, False, m))
        copy = [p for meth, p in self.hub.tg.calls if meth == "copyMessage"][-1]
        self.assertEqual(copy["caption"], "הבנים והבנות פרק 3")

    def test_forwarded_with_its_caption_and_edited_only_with_a_link(self):
        s, m = self.src("נקי לגמרי")
        self.assertTrue(self.vc._keep_captions([s]))
        t = self.vp.target("v")
        dd = self.hub.dedupe
        dd.start = lambda: None

        def res(text):
            u1 = type("UpdateMessageID", (), {"random_id": 7, "id": 501})()
            msg = SimpleNamespace(id=501, message=text, entities=[])
            u2 = SimpleNamespace(message=msg)
            return SimpleNamespace(updates=[u1, u2])
        self.vc._arrived(t, [s], [7], ["X"], res("נקי לגמרי"), "scan", kept=True)
        self.assertFalse(self.db.q("SELECT * FROM vp_capfix"))                 # clean: nothing to edit
        self.vc._arrived(t, [s], [7], ["X"], res("עם קישור t.me/abc"), "scan", kept=True)
        row = self.db.one("SELECT * FROM vp_capfix")
        self.assertEqual((row["caption"], row["by_acct"]), ("עם קישור", "scan"))


# ================================================================================================ ⏸
class PauseTests(Base):
    def test_pause_stops_the_rounds(self):
        self.vc.set_paused(True)
        self.assertTrue(self.vc.paused())
        self.assertEqual(run(self.vc.round()), 0)
        self.assertIn("⏸ השליחה למחסן עצורה", self.vc.status_text())
        self.assertEqual(self.vc.pause_button()["callback_data"], "vc:resume")

    def test_the_button_toggles_and_the_banner_follows(self):
        self.hub.vault.control_message = mock.AsyncMock()
        run(self.vc.callback(1, 7, "vc:pause", "cb", None))
        self.assertTrue(self.vc.paused())
        self.hub.vault.control_message.assert_awaited()
        run(self.vc.callback(1, 7, "vc:resume", "cb", None))
        self.assertFalse(self.vc.paused())

    def test_on_the_pinned_banner(self):
        rows = self.hub.vault.control_rows()
        datas = [b["callback_data"] for row in rows for b in row]
        self.assertIn("vc:pause", datas)
        self.assertIn("crew:show", datas)

    def test_asked_for_titles_wait_too(self):
        self.vc.set_paused(True)
        with mock.patch.object(self.vp, "run_queue", mock.AsyncMock()) as rq, mock.patch("asyncio.sleep", mock.AsyncMock()):
            run(self.vp._kick_run())
        rq.assert_not_awaited()


# ================================================================================================ the old ones
class RecapTests(Base):
    def placed(self, text):
        mid, sids = add_title(self.db, "סרט", "movie", ((0, 0),))
        s = dict(self.db.one("SELECT * FROM movie_sources WHERE id=?", (sids[0],)))
        say_text(self.db, s["chat_id"], s["msg_id"], text)
        t = self.vp.target("v")
        self.db.x("INSERT INTO vp_files(tkey,source_id,movie_id,post,chat_id,msg_id,label,added) VALUES(?,?,?,?,?,?,?,?)",
                  ("v", sids[0], mid, 77, t["chat_id"], 9001, "", time.time()))
        return t

    def test_the_bot_edits_its_own_without_the_account(self):
        self.placed("הסרט המלא HD @movies_il")
        oc = self.hub.origrecap
        oc.sleep = mock.AsyncMock()
        self.hub.dedupe._pace_edit = mock.AsyncMock()
        with mock.patch.object(self.hub.tguser, "configured", return_value=False):
            n = run(oc.step())
        self.assertEqual(n, 1)
        edit = [p for meth, p in self.hub.tg.calls if meth == "editMessageCaption"][-1]
        self.assertEqual((edit["message_id"], edit["caption"]), (9001, "הסרט המלא HD"))
        self.assertEqual(oc.status()["done"], oc.status()["posts"])

    def test_through_the_account_by_whoever_sent_it(self):
        t = self.placed("כיתוב מקורי")
        oc = self.hub.origrecap
        oc.sleep = mock.AsyncMock()
        sent = SimpleNamespace(id=9001, media=True, message="כותרת אחידה ישנה", entities=None, out=True, sender_id=100)
        c = SimpleNamespace(get_messages=mock.AsyncMock(return_value=[sent]))
        dd = self.hub.dedupe
        with mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(self.hub.tguser, "peer", mock.AsyncMock(return_value="P")), \
                mock.patch.object(dd, "_bot_id", mock.AsyncMock(return_value=55)), \
                mock.patch.object(dd, "_edit_caption", mock.AsyncMock(return_value=True)) as ed:
            run(oc.round(t))
        self.assertEqual(ed.await_args[0][2], "כיתוב מקורי")
        oc.sleep.assert_awaited()                                              # an account edits slowly

    def test_already_right_is_left_alone(self):
        t = self.placed("כיתוב מקורי")
        oc = self.hub.origrecap
        same = SimpleNamespace(id=9001, media=True, message="כיתוב מקורי", entities=None, out=True)
        c = SimpleNamespace(get_messages=mock.AsyncMock(return_value=[same]))
        with mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(self.hub.tguser, "peer", mock.AsyncMock(return_value="P")), \
                mock.patch.object(self.hub.dedupe, "_bot_id", mock.AsyncMock(return_value=55)), \
                mock.patch.object(self.hub.dedupe, "_edit_caption", mock.AsyncMock()) as ed:
            self.assertEqual(run(oc.round(t))["fixed"], 0)
        ed.assert_not_awaited()

    def test_paused_or_rebuilding_waits(self):
        self.placed("כיתוב")
        oc = self.hub.origrecap
        self.vc.set_paused(True)
        self.assertEqual(run(oc.step()), 0)
        self.vc.set_paused(False)
        self.db.meta_set("crew:rebuild", str(time.time()))
        with mock.patch.object(self.hub.crew, "left", return_value=(5, 10)):
            self.assertEqual(run(oc.step()), 0)                                # the rebuild writes them anyway

    def test_the_progress_line(self):
        self.placed("כיתוב")
        self.assertIn("✏️ כיתובים מקוריים", self.hub.origrecap.line())


# ================================================================================================ the crew
class CrewTests(Base):
    def test_names(self):
        name, users = self.hub.crew.names({"first_name": "בוט של אממא", "username": "amma_bot"}, 3)
        self.assertIn("עוזר 3", name)
        self.assertTrue(all(u.endswith("_bot") and 5 <= len(u) <= 32 for u in users))
        self.assertEqual(users[0], "amma_h3_bot")

    def test_botfather_limits_stop_it(self):
        from app.storage_crew import CrewError
        with self.assertRaises(CrewError):
            self.hub.crew._refused("Sorry, too many attempts. Please try again in 8320 seconds.")
        with self.assertRaises(CrewError):
            self.hub.crew._refused("That I cannot do. You come to me asking for more than 20 bots.")
        self.hub.crew._refused("Alright, a new bot. How are we going to call it?")       # fine

    def test_making_one_bot(self):
        crew = self.hub.crew
        crew.sleep = mock.AsyncMock()
        answers = iter(["ok", "Alright, a new bot.", "Good. Now let's choose a username",
                        "Sorry, this username is already taken.",
                        "Done! Use this token to access the HTTP API:\n123456789:AAH-abcdefghijklmnopqrstuvwxyz012345678\nKeep it secure"])

        class Conv:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def send_message(self, text):
                pass

            async def get_response(self):
                return SimpleNamespace(raw_text=next(answers))
        c = SimpleNamespace(conversation=lambda *a, **k: Conv(), get_input_entity=mock.AsyncMock(return_value="E"))
        hb = SimpleNamespace(rows=lambda enabled_only=True: [], add=mock.AsyncMock())
        self.hub.helpers = hb
        with mock.patch.object(self.hub.tguser, "configured", return_value=True), \
                mock.patch.object(self.hub.tguser, "client", mock.AsyncMock(return_value=c)), \
                mock.patch.object(crew, "add_to_storage", mock.AsyncMock(return_value=(1, []))), \
                mock.patch.object(crew, "_main", mock.AsyncMock(return_value={"first_name": "בוט", "username": "amma_bot"})):
            res = run(crew.make(1))
        hb.add.assert_awaited_with("123456789:AAH-abcdefghijklmnopqrstuvwxyz012345678")
        self.assertEqual(len(res["made"]), 1)
        self.assertFalse(res["problems"])

    def test_needs_the_personal_account(self):
        from app.storage_crew import CrewError
        with mock.patch.object(self.hub.tguser, "configured", return_value=False):
            with self.assertRaises(CrewError):
                run(self.hub.crew.make(1))

    def test_the_screen(self):
        text, kb = self.hub.crew.screen()
        datas = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("crew:make:7", datas)
        self.assertIn("crew:all", datas)
        self.assertIn("צוות המחסן", text)

    def test_switches(self):
        from app import newdefaults
        self.assertEqual(newdefaults.V2490_NEW, ["orig_captions", "storage_crew"])
        for k in ("orig_captions", "storage_crew"):
            self.assertIn(k, features.LIVE)


if __name__ == "__main__":
    unittest.main()
