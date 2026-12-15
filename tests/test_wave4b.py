"""Wave 4 B (2.11.0): the admin's catalog tools."""
import json
import os
import sys
import time
import unittest

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.movies import genres as G  # noqa: E402
from app.movies.admin_tools import flags_of  # noqa: E402
from tests.test_features import make_hub  # noqa: E402
from tests.test_wave4 import movie  # noqa: E402

KEYS = ["min_file_size", "sample_filter", "exclude_podcasts", "rename_rules", "hide_by_rule", "genre_tmdb_only", "genre_confirm",
        "genre_review_list", "genre_extra_langs", "undo_catalog_edit", "movie_notes", "catalog_export", "catalog_import",
        "audio_lang_badges", "file_tags", "logo_poster_detect", "last_update_info", "net_count"]


def group_msg(db, mid, name, size=700 * 2**20, mime="video/mp4", text=""):
    db.x("INSERT INTO tg_messages(chat_id,msg_id,ts,date,text,kind,file_name,size,mime,duration) VALUES(?,?,?,?,?,?,?,?,?,?)",
         (-100, mid, time.time(), "2026-01-01", text, "video", name, size, mime, 5400))


class ToolsTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.db, self.mv = self.hub.db, self.hub.movies
        self.a = self.mv.admin
        self.hub.core.reg.set_many(KEYS, "on", 1, with_deps=True)

    def titles(self):
        return sorted(r["title"] for r in self.db.q("SELECT title FROM movies WHERE hidden=0"))

    def test_ingest_filters_and_rename(self):
        self.a.add_rename("WWW.SITE.COM", "", False)
        group_msg(self.db, 1, "Inception.2010.1080p.WWW.SITE.COM.mkv")
        group_msg(self.db, 2, "Inception.2010.sample.mkv")
        group_msg(self.db, 3, "Tiny.Movie.2011.mkv", size=5 * 2**20)
        group_msg(self.db, 4, "Some.Show.mp3", mime="audio/mpeg", text="פודקאסט שבועי")
        group_msg(self.db, 5, "Heb.Dub.Frozen.2013.mkv", text="מדובב לעברית")
        self.mv.build()
        names = self.titles()
        self.assertEqual(len(names), 2, names)
        fz = self.db.one("SELECT flags FROM movies WHERE flags!=''")
        self.assertIn("dub", fz["flags"])

    def test_hide_rules_are_reversible(self):
        movie(self.db, "סרט רגיל")
        movie(self.db, "סרט פורנו")
        r = self.a.add_hide_rule("word", "פורנו")
        self.assertEqual(r["hidden"], 1)
        self.db.x("UPDATE movies SET hidden=1 WHERE title='סרט רגיל'")            # a manual hide
        self.a.del_hide_rule(r["id"])
        self.assertEqual(self.titles(), ["סרט פורנו"])                             # the manual hide stays

    def test_genre_lock_and_tmdb_only(self):
        mid, _ = movie(self.db, "א", genres=(35,))
        self.a.genre_src(mid, "caption")
        self.assertTrue(self.a.genre_info(mid)["guessed"])
        self.assertEqual(self.a.guessed()["total"], 1)
        res = {"title": "א", "title_en": "", "year": 2020, "overview": "", "poster": "/p.jpg", "backdrop": "", "rating": 7,
               "votes": 9, "tmdb_id": 5, "genre_ids": [18], "lang": "ko"}
        self.mv._apply_tmdb(mid, res)
        gl = sorted(g["genre"] for g in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,)))
        self.assertEqual(gl, [18, 90003])                       # caption guess dropped, Korean added
        self.a.set_genres(mid, [28], 1)
        self.mv._apply_tmdb(mid, res)
        self.assertEqual([g["genre"] for g in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))], [28])
        self.assertEqual(self.a.guessed()["total"], 0)

    def test_edit_undo_and_poster_lock(self):
        mid, _ = movie(self.db, "שם ישן", year=2000)
        self.a.edit(mid, {"title": "שם חדש", "year": 2001, "note": "לבדוק", "poster": "/x.jpg"}, 1)
        log = self.a.history(mid)
        self.assertEqual({l["field"] for l in log}, {"title", "year", "note", "poster"})
        res = {"title": "שם חדש", "title_en": "", "year": 2001, "overview": "", "poster": "/tmdb.jpg", "backdrop": "", "rating": 7,
               "votes": 9, "tmdb_id": 5, "genre_ids": []}
        self.mv._apply_tmdb(mid, res)
        self.assertEqual(self.db.one("SELECT poster FROM movies WHERE id=?", (mid,))["poster"], "/x.jpg")   # locked
        t = next(l for l in log if l["field"] == "title")
        self.a.undo(t["id"], 1)
        self.assertEqual(self.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "שם ישן")
        with self.assertRaises(ValueError):
            self.a.undo(t["id"], 1)

    def test_export_import(self):
        mid, _ = movie(self.db, "א", genres=(35,))
        data, mime = self.a.export("csv")
        self.assertTrue(mime.startswith("text/csv"))
        text = data.decode("utf-8").replace(",א,", ",א מתוקן,")
        r = self.a.import_rows(text, 1)
        self.assertEqual(r["ok"], 1)
        self.assertEqual(self.db.one("SELECT title FROM movies WHERE id=?", (mid,))["title"], "א מתוקן")
        r = self.a.import_rows(json.dumps([{"id": 99999, "title": "x"}, {"id": mid, "genres": "לא קיים"}]), 1)
        self.assertEqual((r["ok"], len(r["errors"])), (0, 2))

    def test_flags(self):
        self.assertEqual(flags_of("Movie.HebDub.mkv"), "dub")
        self.assertEqual(flags_of("Movie", "כתוביות צרובות"), "hard")
        self.assertEqual(flags_of("Movie.HebSub.srt"), "sub")
        self.assertEqual(flags_of("Movie.2020.mkv"), "")

    def test_extra_lang_genres(self):
        self.assertIn(90004, G.from_tmdb([18], "tr"))
        self.assertIn(90006, G.from_tmdb([16], "ja"))
        self.hub.core.reg.set_state("genre_extra_langs", "off", 1, force=True)
        self.assertNotIn(90004, G.from_tmdb([18], "tr"))


if __name__ == "__main__":
    unittest.main()
