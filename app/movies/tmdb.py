"""TMDB (themoviedb.org) lookup: Hebrew title, overview, poster, backdrop, rating and genres for a parsed title.

Key: a free "API Key (v3)" (32 hex chars) or "API Read Access Token" (long eyJ... string) from
https://www.themoviedb.org/settings/api . Stored encrypted (/settmdb) or in TMDB_API_KEY.
"""
import asyncio
import difflib
import re
import time

from .parse import norm

API = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"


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

    def __init__(self, client, key: str, concurrency: int = 6):
        self.client = client
        self.key = key.strip()
        self.sem = asyncio.Semaphore(concurrency)

    def _auth(self, params: dict) -> tuple[dict, dict]:
        if self.key.startswith("eyJ") or len(self.key) > 40:
            return params, {"Authorization": f"Bearer {self.key}", "accept": "application/json"}
        return {**params, "api_key": self.key}, {"accept": "application/json"}

    async def get(self, path: str, **params) -> dict:
        params, headers = self._auth({k: v for k, v in params.items() if v not in (None, "")})
        q = "&".join(f"{k}={_enc(str(v))}" for k, v in params.items())
        async with self.sem:
            for attempt in range(4):
                r = await self.client.get(f"{API}{path}?{q}", headers=headers, timeout=20)
                if r.status_code == 429:                     # bug_tmdb_ratelimit: wait as long as TMDB asks, and slow down for a while
                    try:
                        ra = float((getattr(r, "headers", {}) or {}).get("retry-after") or 0)
                    except (TypeError, ValueError):
                        ra = 0
                    TMDB.slow_until = time.time() + 30
                    await asyncio.sleep(min(max(ra, 1.5 * (attempt + 1)), 20))
                    continue
                break
            if time.time() < TMDB.slow_until:
                await asyncio.sleep(0.4)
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

    async def find(self, title: str, year: int = 0, kind: str = "movie", alt: str = "") -> dict | None:
        """Best match for a title (Hebrew or English). Returns a normalized dict or None."""
        path = "/search/tv" if kind == "series" else "/search/movie"
        ykey = "first_air_date_year" if kind == "series" else "year"
        best, best_score = None, 0.0
        tried = set()
        for q in [t for t in (title, alt) if t]:
            for y in ([year, 0] if year else [0]):
                if (q, y) in tried:
                    continue
                tried.add((q, y))
                data = await self.get(path, query=q, language="he-IL", include_adult="false", **({ykey: y} if y else {}))
                for res in (data.get("results") or [])[:8]:
                    sc = _score(res, q, year, kind)
                    if sc > best_score:
                        best, best_score = res, sc
                if best_score >= 1.6:
                    break
            if best_score >= 1.6:
                break
        if not best or best_score < 0.95:
            return None
        out = _normal(best, kind)
        if not out["overview"]:                     # no Hebrew text: take the English overview
            try:
                d = await self.get(f"/{'tv' if kind == 'series' else 'movie'}/{best['id']}", language="en-US")
                out["overview"] = d.get("overview") or ""
                out["title_en"] = out["title_en"] or d.get("title") or d.get("name") or ""
            except TMDBError:
                pass
        return out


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
