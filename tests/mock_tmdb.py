"""A fake TMDB for the 2.39.0 tests and tools/bench_catalog.py: answers like TMDB (search, details with
append_to_response, genre lists, discover, keywords), with an optional delay per request and an optional rate limit
that answers 429 + Retry-After like the real one. No network."""
from __future__ import annotations

import asyncio
import time
import urllib.parse

MOVIE_GENRES = {28: ("אקשן", "Action"), 12: ("הרפתקאות", "Adventure"), 16: ("אנימציה", "Animation"), 35: ("קומדיה", "Comedy"),
                80: ("פשע", "Crime"), 99: ("דוקומנטרי", "Documentary"), 18: ("דרמה", "Drama"), 10751: ("משפחה", "Family"),
                14: ("פנטזיה", "Fantasy"), 36: ("היסטוריה", "History"), 27: ("אימה", "Horror"), 10402: ("מוזיקה", "Music"),
                9648: ("מסתורין", "Mystery"), 10749: ("רומנטיקה", "Romance"), 878: ("מדע בדיוני", "Science Fiction"),
                10770: ("סרט טלוויזיה", "TV Movie"), 53: ("מותחן", "Thriller"), 10752: ("מלחמה", "War"), 37: ("מערבון", "Western")}
TV_GENRES = {10759: ("Action & Adventure", "Action & Adventure"), 16: ("אנימציה", "Animation"), 35: ("קומדיה", "Comedy"),
             80: ("פשע", "Crime"), 99: ("דוקומנטרי", "Documentary"), 18: ("דרמה", "Drama"), 10751: ("משפחה", "Family"),
             10762: ("ילדים", "Kids"), 9648: ("מסתורין", "Mystery"), 10763: ("חדשות", "News"), 10764: ("ריאליטי", "Reality"),
             10765: ("Sci-Fi & Fantasy", "Sci-Fi & Fantasy"), 10766: ("אופרת סבון", "Soap"), 10767: ("אירוח", "Talk"),
             10768: ("War & Politics", "War & Politics"), 37: ("מערבון", "Western")}


class Resp:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code = status
        self._d = data
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.content = b""

    def json(self):
        return self._d


class MockTMDB:
    def __init__(self, delay: float = 0.0, rate: float = 0.0, titles: dict | None = None):
        self.delay = delay
        self.rate = rate                      # requests a second before a 429 (0 = never)
        self.titles = titles or {}            # lower-case query -> {"id", "title", "original_title", "year", "kind", ...}
        self.by_id: dict[tuple, dict] = {}
        for t in self.titles.values():
            self.by_id[(t.get("kind", "movie"), t["id"])] = t
        self.extra_movie_genres: dict = {}
        self.renamed: dict = {}
        self.discover = None                  # fn(params) -> list of results
        self.keywords: dict[str, list] = {}   # query -> results
        self.calls: list[str] = []
        self.paths: list[str] = []
        self.force_429: int = 0
        self.n429 = 0
        self._win: list[float] = []

    def add(self, query: str, **t) -> None:
        t.setdefault("kind", "movie")
        self.titles[query.lower()] = t
        self.by_id[(t["kind"], t["id"])] = t

    async def get(self, url, headers=None, timeout=None, **kw):
        if self.delay:
            await asyncio.sleep(self.delay)
        u = urllib.parse.urlparse(url)
        path = u.path.replace("/3", "", 1)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.calls.append(url)
        self.paths.append(path)
        if self.force_429:
            self.force_429 -= 1
            self.n429 += 1
            return Resp(429, {"status_message": "slow down"}, {"Retry-After": "0"})
        if self.rate:
            now = time.monotonic()
            self._win = [t for t in self._win if now - t < 1.0]
            if len(self._win) >= self.rate:
                self.n429 += 1
                return Resp(429, {"status_message": "slow down"}, {"Retry-After": "1"})
            self._win.append(now)
        return Resp(200, self.answer(path, q))

    async def post(self, url, **kw):
        return Resp(404, {})

    # ------------------------------------------------------------------ answers
    def answer(self, path: str, q: dict):
        he = q.get("language", "").startswith("he")
        if path in ("/genre/movie/list", "/genre/tv/list"):
            src = dict(MOVIE_GENRES if "movie" in path else TV_GENRES)
            if "movie" in path:
                src.update(self.extra_movie_genres)
            out = []
            for gid, (h, e) in src.items():
                h = self.renamed.get(gid, h)
                out.append({"id": gid, "name": h if he else e})
            return {"genres": out}
        if path.startswith("/search/keyword"):
            return {"results": self.keywords.get(q.get("query", ""), [])}
        if path.startswith("/search/"):
            kind = "series" if path.endswith("/tv") else "movie"
            t = self.titles.get(q.get("query", "").lower())
            if not t or t.get("kind", "movie") != kind:
                return {"results": []}
            y = int(q.get("year") or q.get("first_air_date_year") or 0)
            if y and t.get("year") and y != t["year"]:
                return {"results": []}
            return {"results": [self._res(t)]}
        if path.startswith("/discover/"):
            return {"results": self.discover(q) if self.discover else [], "page": int(q.get("page", 1))}
        if path.startswith("/configuration/countries"):
            return [{"iso_3166_1": "US", "english_name": "United States", "native_name": "ארצות הברית"}]
        if path.startswith("/collection/"):
            return {"parts": []}
        parts = path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] in ("movie", "tv") and parts[1].isdigit():
            kind = "series" if parts[0] == "tv" else "movie"
            t = self.by_id.get((kind, int(parts[1])))
            if t is None:
                return {"id": int(parts[1]), "genres": []}
            if len(parts) > 2:                       # /tv/{id}/season/{n}
                return {"air_date": f"{t.get('year', 2000)}-01-01", "episodes": [{}] * 8, "poster_path": f"/s{parts[3]}.jpg"}
            return self._details(t, he)
        return {}

    def _res(self, t):
        date = f"{t.get('year', 2000)}-05-01"
        return {"id": t["id"], "title": t.get("title"), "name": t.get("title"), "original_title": t.get("original_title", t.get("title")),
                "original_name": t.get("original_title", t.get("title")), "release_date": date, "first_air_date": date,
                "overview": t.get("overview", ""), "poster_path": t.get("poster", "/p.jpg"), "backdrop_path": t.get("backdrop", "/b.jpg"),
                "vote_average": t.get("rating", 7.0), "vote_count": 500, "genre_ids": t.get("genre_ids", [18]), "popularity": 50,
                "original_language": t.get("lang", "en"), "origin_country": t.get("countries", ["US"]), "adult": t.get("adult", False)}

    def _details(self, t, he):
        r = self._res(t)
        r.update({"genres": [{"id": g} for g in t.get("genre_ids", [18])],
                  "production_countries": [{"iso_3166_1": c} for c in t.get("countries", ["US"])],
                  "translations": {"translations": [{"iso_639_1": "en", "data": {"overview": t.get("overview_en", "An English overview."),
                                                                                  "title": t.get("original_title", "")}}]},
                  "images": {"logos": t.get("logos", [{"iso_639_1": "en", "file_path": "/logo.png", "vote_average": 5, "width": 500}])},
                  "keywords": {"keywords": [{"id": k} for k in t.get("keywords", [])]},
                  "credits": {"cast": [{"id": i, "name": f"שחקן {i}"} for i in range(1, 8)], "crew": []},
                  "runtime": t.get("runtime", 110), "belongs_to_collection": t.get("collection")})
        return r
