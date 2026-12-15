"""tests_parse_names (wave 8): real-looking file names and captions with the expected result."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.movies.parse import norm, parse  # noqa: E402

CASES = [
    # (file name, caption) -> (title, year, season, episode)
    (("The.Dark.Knight.2008.1080p.BluRay.x264.mkv", ""), ("The Dark Knight", 2008, 0, 0)),
    (("Inception.2010.720p.WEB-DL.mkv", ""), ("Inception", 2010, 0, 0)),
    (("1917.2019.1080p.mkv", ""), ("1917", 2019, 0, 0)),
    (("2012.2009.BluRay.mkv", ""), ("2012", 2009, 0, 0)),
    (("300.2006.mkv", ""), ("300", 2006, 0, 0)),
    (("Breaking.Bad.S02E05.720p.WEB-DL.mkv", ""), ("Breaking Bad", 0, 2, 5)),
    (("BreakingBad.S01E01.720p.mkv", ""), ("Breaking Bad", 0, 1, 1)),
    (("GameOfThrones.S08E06.mkv", ""), ("Game Of Thrones", 0, 8, 6)),
    (("The.Office.US.2x03.mkv", ""), ("The Office US", 0, 2, 3)),
    (("Inception.٢٠١٠.mkv", ""), ("Inception", 2010, 0, 0)),
    (("", "🎬 הנוקם האפל (2008) | מתורגם"), ("הנוקם האפל", 2008, 0, 0)),
    (("", "פאודה עונה 3 פרק 4"), ("פאודה", 0, 3, 4)),
    (("[Group] Spirited.Away.2001.1080p.mkv", ""), ("Spirited Away", 2001, 0, 0)),
    (("@channel_name Avatar.2009.mkv", ""), ("Avatar", 2009, 0, 0)),
]
NONE = [("video_2024-01-01.mp4", ""), ("IMG_1234.mp4", ""), ("2012.mkv", "")]


class ParseNames(unittest.TestCase):
    def test_cases(self):
        for (fn, cap), (title, year, season, episode) in CASES:
            with self.subTest(fn or cap):
                r = parse(fn, cap)
                self.assertIsNotNone(r, fn or cap)
                self.assertEqual((r["title"], r["year"], r["season"], r["episode"]), (title, year, season, episode))

    def test_not_titles(self):
        for fn, cap in NONE:
            with self.subTest(fn):
                self.assertIsNone(parse(fn, cap))

    def test_norm(self):
        self.assertEqual(norm("The Dark Knight"), "dark knight")
        self.assertEqual(norm("צ'אק"), "צאק")
        self.assertEqual(norm("٢٠١٩"), "2019")


if __name__ == "__main__":
    unittest.main()
