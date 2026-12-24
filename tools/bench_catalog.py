"""2.39.0 (section ב.8): a benchmark of the catalog update - scan, build, TMDB enrichment and search - with fake
Telegram and TMDB servers (no network), so before / after can be measured on the same data.

  python3 -I tools/bench_catalog.py --root <the project folder to measure> [--rows 10000] [--groups 61] [--json out.json]

* --rows synthetic file messages in tg_messages (150,000 = the real catalog; 10,000 for quick runs), in --groups groups,
  about 5 files a title (movies in 1-4 qualities, series with episodes), 85% of the titles known to the fake TMDB.
* The fake Telegram answers 100 messages a page with 50 ms per request and honors wait_time like Telethon (it waits
  that long between two requests).
* The fake TMDB answers after 80 ms and allows 45 requests a second (a 429 with Retry-After: 1 above that).
* Prints the time of each stage (until the next stage started), the total, and the search p95 over 200 queries.
The same script measures any version: it only calls Movies.run_all() / browse(), which every version has.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))


def build_data(rows: int, groups: int, seed: int = 7):
    rnd = random.Random(seed)
    words = ["Dark", "Night", "Storm", "Blue", "Silent", "Last", "Iron", "Golden", "Lost", "Red", "Wild", "Secret", "Broken", "Cold",
             "Hidden", "Final", "Burning", "Black", "White", "Deep", "Fallen", "Bright", "Long", "Lonely", "Crimson", "Shadow"]
    nouns = ["River", "City", "Road", "Empire", "Heart", "Garden", "Mountain", "Ocean", "Kingdom", "Signal", "Mirror", "Promise",
             "Harbor", "Island", "Forest", "Machine", "Letter", "Bridge", "Station", "Planet", "Circle", "Dream", "Witness", "Echo"]
    quals = ["480p", "720p", "1080p", "2160p"]
    titles = []
    n_titles = max(10, rows // 5)
    seen = set()
    while len(titles) < n_titles:
        name = f"{rnd.choice(words)} {rnd.choice(nouns)} {rnd.randint(1, 999)}"
        if name in seen:
            continue
        seen.add(name)
        kind = "series" if rnd.random() < 0.15 else "movie"
        titles.append({"name": name, "year": rnd.randint(1980, 2024), "kind": kind, "known": rnd.random() < 0.85})
    msgs: dict[int, list] = {-1000 - g: [] for g in range(groups)}
    gids = list(msgs)
    total = 0
    ti = 0
    while total < rows:
        t = titles[ti % len(titles)]
        ti += 1
        chat = gids[rnd.randrange(groups)]
        files = []
        if t["kind"] == "movie":
            for q in rnd.sample(quals, rnd.randint(1, 3)):
                files.append(f"{t['name'].replace(' ', '.')}.{t['year']}.{q}.WEB-DL.mkv")
        else:
            for s in range(1, rnd.randint(1, 3) + 1):
                for e in range(1, rnd.randint(4, 9)):
                    files.append(f"{t['name'].replace(' ', '.')}.S{s:02d}E{e:02d}.{rnd.choice(quals)}.mkv")
        for f in files:
            if total >= rows:
                break
            msgs[chat].append(f)
            total += 1
    return titles, msgs


def fake_message(i: int, name: str):
    import datetime
    return SimpleNamespace(id=i, date=datetime.datetime(2024, 1, 1), message="", text="", sender_id=1, sender=None,
                           reply_to_msg_id=None, action=None, photo=None, voice=None, audio=None, sticker=None, poll=None,
                           video=True, document=None, media=None, grouped_id=None,
                           file=SimpleNamespace(name=name, size=1500 * 2**20, mime_type="video/x-matroska", duration=5400,
                                                width=1920, height=1080))


class FakeTelegram:
    """iter_messages like Telethon: pages of 100, 50 ms a request, wait_time between requests, min_id / reverse."""

    def __init__(self, msgs: dict, latency: float = 0.05):
        self.msgs = msgs
        self.latency = latency
        self.requests = 0

    def iter_messages(self, ent, filter=None, min_id=0, reverse=False, wait_time=None, limit=None, offset_id=0, **kw):
        chat = ent
        names = self.msgs.get(chat, [])
        ids = list(range(1, len(names) + 1))
        start = max(min_id or 0, offset_id or 0)
        ids = [i for i in ids if i > start]
        if not reverse:
            ids.reverse()
        bench = self
        wait = 1.0 if wait_time is None and False else (wait_time or 0)

        async def gen():
            last = None
            for p in range(0, len(ids), 100):
                if last is not None and wait:
                    gap = wait - (time.monotonic() - last)
                    if gap > 0:
                        await asyncio.sleep(gap)
                await asyncio.sleep(bench.latency)
                bench.requests += 1
                last = time.monotonic()
                for i in ids[p:p + 100]:
                    yield fake_message(i, names[i - 1])
        return gen()

    async def get_entity(self, x):
        return x


def make_hub(root: str, db_path: str):
    sys.path.insert(0, root)
    from tests import _httpx_stub
    _httpx_stub.install()
    from tests.test_features import AIRouter, FakeClient, Hub, Jobs, Settings, ok
    from app.db import DB

    class TG:
        calls = []

        async def call(self, method, **p):
            return {"message_id": 1}

        async def send_message(self, *a, **k):
            return {"message_id": 1}
    s = Settings(bot_token="1:T", admin_ids={1}, allowed_ids=set(), secret_key="k", tg_api_id=1, tg_api_hash="h")
    db = DB(db_path)
    hub = Hub(s, db, TG(), AIRouter(db, "k", FakeClient([("groq", [ok()])]), 5))
    hub.jobs = Jobs(hub)
    return hub


async def bench(root: str, rows: int, groups: int) -> dict:
    sys.path.insert(0, os.path.join(HERE, "..", "tests"))
    from mock_tmdb import MockTMDB
    titles, msgs = build_data(rows, groups)
    d = tempfile.mkdtemp(prefix="bench-")
    hub = make_hub(root, os.path.join(d, "hub.db"))
    from app.tguser import store as tgstore
    from app.version import APP_VERSION
    for chat in msgs:
        tgstore.upsert_group(hub.db, chat, f"group {chat}")
    tm = MockTMDB(delay=0.08, rate=45)
    for i, t in enumerate(titles):
        if t["known"]:
            tm.add(t["name"], id=10_000 + i, title=t["name"], original_title=t["name"], year=t["year"],
                   kind=t["kind"], overview="תקציר בעברית", genre_ids=[18, 28])
    hub.router.client = tm
    tg = FakeTelegram(msgs)
    tgu = hub.tguser

    async def client():
        return tg

    async def peer(chat):
        return chat
    tgu.client = client
    tgu.peer = peer
    tgu.configured = lambda: True
    hub.movies.set_tmdb_key("0123456789abcdef0123456789abcdef")
    await asyncio.sleep(0.2)                     # (2.39.0 fetches the genre lists after a new key)
    marks: list[tuple[float, str]] = []
    t0 = time.monotonic()

    def progress(text):
        if text.startswith("בונה"):
            stage = "build"
        elif "TMDB" in text or "פוסטרים" in text:
            stage = "enrich"
        else:
            stage = "scan"
        if not marks or marks[-1][1] != stage:
            marks.append((time.monotonic() - t0, stage))
    tm.calls.clear()
    tm.paths.clear()
    rep = await hub.movies.run_all(scan=True, progress=progress, ai=False)
    total = time.monotonic() - t0
    stages = {}
    for i, (at, st) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else total
        stages[st] = stages.get(st, 0) + (end - at)
    st = hub.movies.stats()
    # search: 200 queries (a word of a known title, Hebrew and English mixed in)
    rnd = random.Random(3)
    qs = [rnd.choice(titles)["name"].split()[rnd.randint(0, 1)] for _ in range(200)]
    lat = []
    for q in qs:
        a = time.perf_counter()
        hub.movies.browse(q=q, limit=20)
        lat.append((time.perf_counter() - a) * 1000)
    lat.sort()
    out = {"version": APP_VERSION, "rows": rows, "groups": groups, "titles_generated": len(titles),
           "stages_sec": {k: round(v, 1) for k, v in stages.items()}, "total_sec": round(total, 1),
           "telegram_requests": tg.requests, "tmdb_requests": len(tm.calls),
           "tmdb_429": tm.n429,
           "catalog_titles": st["titles"], "with_poster": st["with_poster"],
           "search_p50_ms": round(statistics.median(lat), 2), "search_p95_ms": round(lat[int(len(lat) * 0.95) - 1], 2),
           "summary": rep["short"]}
    return out


async def bench_search(root: str, n: int) -> dict:
    """Search alone over n titles (150,000 = the target): p50 / p95 of 300 queries, English and Hebrew."""
    d = tempfile.mkdtemp(prefix="bench-search-")
    hub = make_hub(root, os.path.join(d, "hub.db"))
    from app.version import APP_VERSION
    rnd = random.Random(5)
    he = ["השומר", "הנוקם", "האפל", "מלך", "האריות", "ספינה", "ים", "לילה", "שקט", "אהבה", "מלחמה", "עולם", "חלום", "סוד", "דרך",
          "עיר", "גשר", "אחרון", "הראשון", "גיבור", "הבית", "זהב", "אש", "רוח", "כוכב", "שמש", "ירח"]
    en = ["Dark", "Night", "Storm", "Blue", "Silent", "Iron", "Golden", "Lost", "Wild", "Secret", "River", "City", "Empire", "Heart",
          "Ocean", "Kingdom", "Signal", "Mirror", "Harbor", "Island", "Forest", "Machine", "Letter", "Bridge", "Station", "Planet"]
    rows = []
    for i in range(n):
        t = " ".join(rnd.sample(he, 2)) + f" {i}"
        e = " ".join(rnd.sample(en, 2)) + f" {i}"
        rows.append((f"movie:{i}", "movie", t, e, e, 1990 + i % 35, time.time() - i))
    with hub.db._lock:
        hub.db.conn.executemany("INSERT INTO movies(key,type,title,title_en,orig_title,year,added) VALUES(?,?,?,?,?,?,?)", rows)
        hub.db.conn.commit()
    try:                                          # (2.39.0: the Hebrew index is built in the background; here at once)
        from app.movies import hesearch as HS
        HS.ensure(hub.db)
        while HS.sync(hub.db, 50000):
            pass
    except ImportError:
        pass
    qs = [rnd.choice(he) for _ in range(150)] + [rnd.choice(en) for _ in range(150)]
    qs += ["השמר", "הנקם"]                         # defective spelling (2.39.0 finds "השומר" / "הנוקם")
    lat = []
    found_defective = 0
    hub.movies.browse(q="warmup", limit=20)
    for q in qs:
        a = time.perf_counter()
        r = hub.movies.browse(q=q, limit=20)
        ms = (time.perf_counter() - a) * 1000
        lat.append(ms)
        if q in ("השמר", "הנקם") and r["items"]:
            found_defective += 1
    lat.sort()
    return {"version": APP_VERSION, "titles": n, "queries": len(qs), "p50_ms": round(statistics.median(lat), 2),
            "p95_ms": round(lat[int(len(lat) * 0.95) - 1], 2), "defective_spelling_found": f"{found_defective}/2"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(HERE))
    ap.add_argument("--rows", type=int, default=10000)
    ap.add_argument("--groups", type=int, default=61)
    ap.add_argument("--json", default="")
    ap.add_argument("--search", type=int, default=0, help="only the search, over this many titles (150000)")
    a = ap.parse_args()
    os.environ.setdefault("HUB_DISABLE_TTS", "1")
    if a.search:
        res = asyncio.run(bench_search(os.path.abspath(a.root), a.search))
    else:
        res = asyncio.run(bench(os.path.abspath(a.root), a.rows, a.groups))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
