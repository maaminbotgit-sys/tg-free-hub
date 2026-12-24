"""TMDB (themoviedb.org) lookup: Hebrew title, overview, poster, backdrop, rating and genres for a parsed title.

Key: a free "API Key (v3)" (32 hex chars) or "API Read Access Token" (long eyJ... string) from
https://www.themoviedb.org/settings/api . Stored encrypted (/settmdb) or in TMDB_API_KEY.
"""
import asyncio
import difflib
import re
import time

from .fastpool import TokenBucket
from .parse import norm

API = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"
BUCKET = TokenBucket(40.0, burst=8)      # 2.39.0: every TMDB call of the bot shares this rate


class TMDBError(Exception):
    pass


def img(path: str, size: str = "w342") -> str:
    if path and path.startswith("http://"):              # bug_poster_http: the mini app (https) does not load http pictures
        return "https://" + path[7:]
    if path and path.startswith("http"):
        return path
    return f"{IMG}{size}{path}" if path else ""


class TMDB:
    slow_until = 0.0
    last_ok = 0.0                 # adv_banner_health_lights: when TMDB last answered fine / failed
    last_fail: tuple = (0.0, "")

    calls = 0
    hits_429 = 0

    def __init__(self, client, key: str, concurrency: int = 64, bucket=None):
        self.client = client
        self.key = key.strip()
        self.sem = asyncio.Semaphore(concurrency)         # connections at once; the rate is the bucket's
        self.bucket = bucket
        if bucket is None:
            from .fastpool import speed
            r = float(speed("tmdb_rate", 40))
            if BUCKET.max_rate != r:                      # SPEED_TMDB_RATE in .env
                BUCKET.max_rate = BUCKET.rate = r

    def _auth(self, params: dict) -> tuple[dict, dict]:
        if self.key.startswith("eyJ") or len(self.key) > 40:
            return params, {"Authorization": f"Bearer {self.key}", "accept": "application/json"}
        return {**params, "api_key": self.key}, {"accept": "application/json"}

    async def get(self, path: str, **params) -> dict:
        """2.39.0: one global token bucket (about 40 a second, TMDB's documented limit per IP) instead of a fixed wait;
        a 429 waits exactly Retry-After, slows the bucket down, and it grows back by itself."""
        params, headers = self._auth({k: v for k, v in params.items() if v not in (None, "")})
        q = "&".join(f"{k}={_enc(str(v))}" for k, v in params.items())
        bucket = self.bucket if self.bucket is not None else BUCKET
        async with self.sem:
            for attempt in range(6):
                await bucket.acquire()
                r = await self.client.get(f"{API}{path}?{q}", headers=headers, timeout=20)
                if r.status_code == 429:                     # bug_tmdb_ratelimit: wait as long as TMDB asks, and slow down
                    try:
                        ra = float((getattr(r, "headers", {}) or {}).get("retry-after") or 0)
                    except (TypeError, ValueError):
                        ra = 0
                    TMDB.slow_until = time.time() + 30
                    TMDB.hits_429 += 1
                    await asyncio.sleep(bucket.too_many(ra or 1.0 * (attempt + 1)))
                    continue
                break
        TMDB.calls += 1
        if r.status_code == 200:
            TMDB.last_ok = time.time()
        else:
            TMDB.last_fail = (time.time(), str(r.status_code))
        if r.status_code in (401, 403):
            raise TMDBError("מפתח TMDB לא תקף. בדוק אותו ושלח שוב /settmdb")
        if r.status_code != 200:
            raise TMDBError(f"TMDB החזיר {r.status_code}")
        return r.json()

    async def check(self) -> bool:
        await self.get("/configuration")
        return True

    async def find(self, title: str, year: int = 0, kind: str = "movie", alt: str = "", english: bool = True) -> dict | None:
        """Best match for a title (Hebrew or English). Returns a normalized dict or None.
        2.39.0: the with-year and without-year searches of a name go out together, and the alternative name is asked
        only when the first one had no good enough match (stop at the first good match)."""
        path = "/search/tv" if kind == "series" else "/search/movie"
        ykey = "first_air_date_year" if kind == "series" else "year"
        best, best_score = None, 0.0
        variants = []
        for q in [t for t in (title, alt) if t]:
            for y in ([year, 0] if year else [0]):
                if (q, y) not in variants:
                    variants.append((q, y))

        async def ask(qq, y):
            return qq, await self.get(path, query=qq, language="he-IL", include_adult="false", **({ykey: y} if y else {}))

        # the most likely variant first (the name with its year): under a rate limit, a request not sent is the fastest one
        first, rest = variants[:1], variants[1:]
        for batch in (first, rest):
            if not batch:
                continue
            for qq, data in await asyncio.gather(*(ask(qq, y) for qq, y in batch)):     # the rest together, in parallel
                for res in (data.get("results") or [])[:8]:
                    sc = _score(res, qq, year, kind)
                    if sc > best_score:
                        best, best_score = res, sc
            if best_score >= GOOD:
                break
        if not best or best_score < 0.95:
            return None
        out = _normal(best, kind)
        if english and not out["overview"]:             # no Hebrew text: take the English overview
            try:
                d = await self.get(f"/{'tv' if kind == 'series' else 'movie'}/{best['id']}", language="en-US")
                out["overview"] = d.get("overview") or ""
                out["title_en"] = out["title_en"] or d.get("title") or d.get("name") or ""
            except TMDBError:
                pass
        return out

    async def details(self, tmdb_id: int, kind: str = "movie") -> dict:
        """2.39.0: everything about a title in ONE call: Hebrew details, the English overview (translations), poster /
        backdrop / logo (images), cast and crew, keywords, age ratings, genres, countries."""
        k = "tv" if kind == "series" else "movie"
        app = ["credits", "videos", "similar", "watch/providers", "external_ids", "translations", "images", "keywords",
               "content_ratings" if k == "tv" else "release_dates"]
        return await self.get(f"/{k}/{int(tmdb_id)}", language="he-IL", append_to_response=",".join(app),
                              include_image_language="he,en,null", include_video_language="he,en,null")


def normal_from_details(d: dict, kind: str) -> dict:
    """A details answer (/movie/{id}, /tv/{id}) in the shape of a search result (for _apply_tmdb)."""
    res = {**d, "genre_ids": [g["id"] for g in d.get("genres") or [] if g.get("id")]}
    out = _normal(res, kind)
    out["countries"] = countries_of(d)
    return out


GOOD = 1.6                     # a score this high stops the search (the exact name and the right year)


def english_overview(d: dict) -> tuple[str, str]:
    """(overview, title) in English from a details answer with translations."""
    for t in ((d.get("translations") or {}).get("translations") or []):
        if t.get("iso_639_1") == "en":
            data = t.get("data") or {}
            return (data.get("overview") or "").strip(), data.get("title") or data.get("name") or ""
    return "", ""


def best_logo(d: dict) -> str:
    """The title's official logo: Hebrew first, then English, then one without a language (the widest wins a tie)."""
    logos = (d.get("images") or {}).get("logos") or []
    for lang in ("he", "en", None):
        cand = [x for x in logos if x.get("iso_639_1") == lang and x.get("file_path")]
        if cand:
            cand.sort(key=lambda x: (-(x.get("vote_average") or 0), -(x.get("width") or 0)))
            return cand[0]["file_path"]
    return ""


def countries_of(d: dict) -> list[str]:
    out = [c.get("iso_3166_1") for c in (d.get("production_countries") or []) if c.get("iso_3166_1")]
    for c in d.get("origin_country") or []:
        if c and c not in out:
            out.append(c)
    return out


def keyword_ids(d: dict) -> list[int]:
    kw = d.get("keywords") or {}
    items = kw.get("keywords") or kw.get("results") or []
    return [int(k["id"]) for k in items if k.get("id")]


def _enc(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


def _year_of(res: dict) -> int:
    d = res.get("release_date") or res.get("first_air_date") or ""
    return int(d[:4]) if re.match(r"\d{4}", d) else 0


def _score(res: dict, q: str, year: int, kind: str) -> float:
    qn = norm(q)
    names = [res.get("title") or res.get("name") or "", res.get("original_title") or res.get("original_name") or ""]
    sim = max((difflib.SequenceMatcher(None, qn, norm(n)).ratio() for n in names if n), default=0)
    if any(norm(n) == qn for n in names if n):
        sim = 1.0
    if sim < 0.55:
        return 0.0
    sc = sim
    ry = _year_of(res)
    if year and ry:
        sc += 0.6 if abs(ry - year) == 0 else (0.35 if abs(ry - year) == 1 else -0.5)
    sc += min(float(res.get("popularity") or 0), 100) / 1000          # tie-breaker only
    if (res.get("vote_count") or 0) < 3:
        sc -= 0.15
    return sc


def _normal(res: dict, kind: str) -> dict:
    title = res.get("title") or res.get("name") or ""
    orig = res.get("original_title") or res.get("original_name") or ""
    return {
        "tmdb_id": int(res["id"]), "type": kind, "title": title,
        "title_en": orig if re.search(r"[A-Za-z]", orig or "") and not re.search(r"[֐-׿]", orig) else "",
        "year": _year_of(res), "overview": (res.get("overview") or "").strip(),
        "poster": res.get("poster_path") or "", "backdrop": res.get("backdrop_path") or "",
        "rating": round(float(res.get("vote_average") or 0), 1), "votes": int(res.get("vote_count") or 0),
        "genre_ids": res.get("genre_ids") or [], "lang": res.get("original_language") or "",
        "countries": res.get("origin_country") or [],
    }
