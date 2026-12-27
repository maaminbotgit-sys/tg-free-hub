"""2.42.0 huge_split: a "title" that is thousands of different files is split into the real movies.

Why there are such titles: files with an unclear name (video.mp4, 1.mkv, a group's tag) are read as one name. In the
source groups the real name is usually in the message right before or right after the file (and sometimes its logo or
poster, with the name in the caption).

For every file of such a title:
1. The texts around it: up to 3 messages before and after it in its group (photo captions too, the same album first),
   from the database; when they are not there any more, the account reads them from Telegram.
2. Each text that reads as a name -> a TMDB search (cached) -> the movies it can be, each with its length in minutes.
3. The movie whose length is the closest to the file's length wins. When two are about as close (or the file's length
   is not known and there are two names), a live banner in 📣 of the storage group asks which one; the admin taps.
4. The file moves to that title (made from TMDB when it is not in the catalog yet). A file with exactly the same size
   as a file the title already has is a twin: it leaves the catalog instead (dup_gone) - nothing is sent twice, adult
   titles included (they go to the adult vault as always, never anywhere else).
5. What was already sent to a storage is rebuilt: the title's new post copies the file from where it is in that group
   and the old copy is deleted (vp_layout.elsewhere / vp_trash), and the huge post is brought up to date.
A file nobody can name stays where it is: a huge title is never sent to any storage (2.40.6), and once found it stays
"huge" (hs_titles) even when it gets smaller, so its leftovers are never sent as one movie.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from . import features

log = logging.getLogger("hub.split")

KEY = "huge_split"
SCHEMA = """
CREATE TABLE IF NOT EXISTS hs_titles(movie_id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS hs_files(
  source_id INTEGER PRIMARY KEY, huge_id INTEGER NOT NULL, state TEXT NOT NULL,   -- done | twin | ask | none | skip
  movie_id INTEGER NOT NULL DEFAULT 0, tmdb_id INTEGER NOT NULL DEFAULT 0, cands TEXT NOT NULL DEFAULT '', at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hs_state ON hs_files(state, at);
CREATE TABLE IF NOT EXISTS hs_tmdb(q TEXT PRIMARY KEY, data TEXT NOT NULL, at REAL NOT NULL);
"""
NEAR = 3                         # messages before and after a file
PER_ROUND = 300
EVERY = 600
MIN_TOL = 5.0                    # minutes: "about the same length"
TOL_PART = 0.08
CLEAR = 4.0                      # minutes: the winner must be this much closer than the runner-up
CACHE_DAYS = 30
JUNK = re.compile(r"^(?:[#@]\S+\s*)+$|https?://|t\.me/", re.I)


def minutes(sec) -> float:
    return round(float(sec or 0) / 60.0, 1)


class HugeSplit:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.lock = asyncio.Lock()
        self.state = ""

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ which titles
    def known(self, mid: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM hs_titles WHERE movie_id=?", (int(mid),)))

    def find_huge(self) -> list[int]:
        """Titles over the 2.40.6 limits (they are written down, so they stay huge), and the ones written before."""
        from .vault_posts import HUGE
        rows = self.db.q("SELECT id, title FROM movies WHERE hidden=0 AND ((type='movie' AND n_sources>?) OR n_sources>?)",
                         (HUGE["movie"], HUGE["series"]))
        for r in rows:
            self.db.x("INSERT OR IGNORE INTO hs_titles(movie_id,title,at) VALUES(?,?,?)", (r["id"], r["title"] or "", time.time()),
                      mark_dirty=False)
        return [int(r["movie_id"]) for r in self.db.q("SELECT movie_id FROM hs_titles ORDER BY at")]

    def pending(self, huge_id: int, limit: int) -> list[dict]:
        return [dict(r) for r in self.db.q(
            "SELECT s.* FROM movie_sources s WHERE s.movie_id=? AND NOT EXISTS (SELECT 1 FROM hs_files h WHERE h.source_id=s.id "
            "AND (h.state IN ('ask','skip') OR (h.state='none' AND h.at>?))) ORDER BY s.id LIMIT ?",
            (huge_id, time.time() - 7 * 86400, int(limit)))]

    # ------------------------------------------------------------------ 1. the texts around a file
    def _local_near(self, s: dict) -> list[str]:
        chat, mid = s["chat_id"], s["msg_id"]
        out: list[tuple[int, str]] = []
        me = self.db.one("SELECT grouped_id, sender_id FROM tg_messages WHERE chat_id=? AND msg_id=?", (chat, mid)) or \
            self.db.one("SELECT grouped AS grouped_id, 0 AS sender_id FROM src_keep WHERE chat_id=? AND msg_id=?", (chat, mid))
        if me and me["grouped_id"]:
            for r in self.db.q("SELECT msg_id, text FROM tg_messages WHERE chat_id=? AND grouped_id=? AND msg_id!=? AND text!=''",
                               (chat, me["grouped_id"], mid)):
                out.append((-1, r["text"]))                       # the same album first
        for r in self.db.q("SELECT msg_id, text, kind FROM tg_messages WHERE chat_id=? AND msg_id BETWEEN ? AND ? AND msg_id!=? "
                           "AND text!='' AND kind IN ('text','photo')", (chat, mid - NEAR, mid + NEAR, mid)):
            out.append((abs(int(r["msg_id"]) - mid), r["text"]))
        out.sort(key=lambda x: x[0])
        return [t for _d, t in out]

    async def _remote_near(self, chat: int, mids: list[int]) -> dict[int, list[str]]:
        """The account reads the messages around these files (they were cleaned from the database): msg -> texts."""
        tgu = getattr(self.hub, "tguser", None)
        accts = [a for a in (tgu, getattr(getattr(self.hub, "g2", None), "scan_user", None)) if a is not None and a.configured()]
        want = sorted({i for m in mids for i in range(m - NEAR, m + NEAR + 1) if i > 0})
        got: dict[int, str] = {}
        for acct in accts:
            try:
                c = await acct.client()
                ent = await acct.peer(chat)
                for i in range(0, len(want), 100):
                    for m in await c.get_messages(ent, ids=want[i:i + 100]) or []:
                        if m is not None and (getattr(m, "message", "") or ""):
                            got[int(m.id)] = m.message
                break
            except Exception as e:  # noqa: BLE001 - the next account, or nothing
                log.info("split read %s: %s", chat, e)
        out = {}
        for m in mids:
            out[m] = [got[i] for i in sorted(got, key=lambda i: abs(i - m)) if i != m and abs(i - m) <= NEAR]
        return out

    # ------------------------------------------------------------------ 2. names and what TMDB says
    def names(self, texts: list[str], wrong: str) -> list[tuple[str, int]]:
        from .movies import parse as P
        bad = P.norm(wrong or "")
        out: list[tuple[str, int]] = []
        for t in texts[:4]:
            for line in [x.strip() for x in str(t).splitlines() if x.strip()][:3]:
                if JUNK.search(line) or len(line) > 120:
                    continue
                p = P.parse("", line)
                if not p or p.get("type") != "movie":
                    continue
                n = P.norm(p["title"])
                if len(n) < 2 or n == bad or (n, p["year"]) in {(P.norm(a), b) for a, b in out}:
                    continue
                out.append((p["title"], int(p["year"] or 0)))
                break                                           # one name a message
            if len(out) >= 4:
                break
        return out

    def _cached(self, q: str):
        r = self.db.one("SELECT data, at FROM hs_tmdb WHERE q=?", (q,))
        if r and time.time() - float(r["at"]) < CACHE_DAYS * 86400:
            return json.loads(r["data"])
        return None

    def _cache(self, q: str, data) -> None:
        self.db.x("INSERT OR REPLACE INTO hs_tmdb(q,data,at) VALUES(?,?,?)", (q, json.dumps(data, ensure_ascii=False), time.time()),
                  mark_dirty=False)

    async def options(self, title: str, year: int) -> list[dict]:
        """The movies a name can be: [{tmdb_id, title, year, runtime, score}] (a name that matches well only)."""
        from .movies import parse as P
        from .movies.tmdb import _score, _year_of
        q = f"{P.norm(title)}|{year}"
        hit = self._cached(q)
        if hit is not None:
            return hit
        tm = self.hub.movies.tmdb()
        if tm is None:
            return []
        out: list[dict] = []
        for y in ([year, 0] if year else [0]):
            data = await tm.get("/search/movie", query=title, language="he-IL", include_adult="true", **({"year": y} if y else {}))
            for res in (data.get("results") or [])[:6]:
                sc = _score(res, title, year, "movie")
                if sc >= 0.95 and all(o["tmdb_id"] != int(res["id"]) for o in out):
                    out.append({"tmdb_id": int(res["id"]), "title": res.get("title") or res.get("original_title") or "",
                                "orig": res.get("original_title") or "", "year": _year_of(res), "score": round(sc, 2), "runtime": 0})
            if out:
                break
        out.sort(key=lambda o: -o["score"])
        out = out[:3]
        for o in out:
            o["runtime"] = await self.runtime(o["tmdb_id"])
        self._cache(q, out)
        return out

    async def runtime(self, tmdb_id: int) -> int:
        q = f"rt:{int(tmdb_id)}"
        hit = self._cached(q)
        if hit is not None:
            return int(hit)
        try:
            d = await self.hub.movies.tmdb().get(f"/movie/{int(tmdb_id)}", language="he-IL")
            rt = int(d.get("runtime") or 0)
        except Exception:  # noqa: BLE001
            return 0
        self._cache(q, rt)
        return rt

    # ------------------------------------------------------------------ 3. the decision
    @staticmethod
    def by_name(file_name: str, opts: list[dict]) -> dict | None:
        """2.51.4: the option the file's own name is ("@Kande76_Lethal.Seduction.2015.720p" is "Lethal Seduction (2015)"):
        the same words, and the same year when both have one (a year off is fine)."""
        from .movies import parse as P
        name = re.sub(r"^@\w+?_", "", file_name or "")              # a channel's @tag stuck to the name
        p = P.parse(name) or {}
        mine = {P.norm(t) for t in (p.get("title_en"), p.get("title_he"), p.get("title")) if t}
        mine.discard("")
        if not mine:
            return None
        year = int(p.get("year") or 0)
        hits = [o for o in opts if ({P.norm(o.get("title") or ""), P.norm(o.get("orig") or "")} & mine)
                and (not year or not o.get("year") or abs(int(o["year"]) - year) <= 1)]
        return hits[0] if len(hits) == 1 else None

    def resolve_asked(self, limit: int = 300) -> int:
        """Files waiting for a choice whose own name already says which one. -> how many (moved by the caller)."""
        return len(self._asked_by_name(limit))

    def _asked_by_name(self, limit: int) -> list[tuple[dict, dict, int]]:
        out = []
        for r in self.db.q("SELECT h.source_id, h.huge_id, h.cands, s.* FROM hs_files h JOIN movie_sources s ON s.id=h.source_id "
                           "WHERE h.state='ask' ORDER BY h.at LIMIT ?", (int(limit),)):
            try:
                opts = json.loads(r["cands"] or "[]")
            except ValueError:
                continue
            hit = self.by_name(r["name"] or "", opts)
            if hit:
                out.append((dict(r), hit, int(r["huge_id"])))
        return out

    @staticmethod
    def decide(file_min: float, opts: list[dict]) -> tuple[str, list[dict]]:
        """-> ("done", [winner]) | ("ask", [two]) | ("none", [])."""
        uniq: dict[int, dict] = {}
        for o in opts:
            uniq.setdefault(int(o["tmdb_id"]), o)
        opts = list(uniq.values())
        if not opts:
            return "none", []
        if not file_min:                                        # the length of the file is not known: by the names
            if len(opts) == 1:
                return "done", opts
            return "ask", sorted(opts, key=lambda o: -o.get("score", 0))[:2]
        timed = [o for o in opts if o.get("runtime")]
        if not timed:
            return ("done", opts) if len(opts) == 1 else ("ask", opts[:2])
        for o in timed:
            o["diff"] = round(abs(file_min - o["runtime"]), 1)
        timed.sort(key=lambda o: o["diff"])
        best = timed[0]
        tol = max(MIN_TOL, TOL_PART * best["runtime"])
        if best["diff"] <= tol and (len(timed) == 1 or timed[1]["diff"] - best["diff"] >= CLEAR):
            return "done", [best]
        return "ask", timed[:2]

    # ------------------------------------------------------------------ 4. moving the file
    async def title_for(self, tmdb_id: int) -> int:
        """The catalog title of this TMDB movie (made from TMDB when there is none)."""
        r = self.db.one("SELECT id FROM movies WHERE tmdb_id=? AND type='movie' AND hidden=0 AND id NOT IN "
                        "(SELECT movie_id FROM hs_titles) ORDER BY n_sources DESC LIMIT 1", (int(tmdb_id),))
        if r:
            return int(r["id"])
        from .movies import parse as P
        from .movies.tmdb import normal_from_details
        tm = self.hub.movies.tmdb()
        d = await tm.details(int(tmdb_id), "movie")
        res = normal_from_details(d, "movie")
        key = f"movie:{P.norm(res['title_en'] or res['title'])}:{res['year']}:t{int(tmdb_id)}"
        self.db.x("INSERT OR IGNORE INTO movies(key,type,title,title_en,orig_title,year,added) VALUES(?,?,?,?,?,?,?)",
                  (key, "movie", res["title"], res["title_en"], res["title"], res["year"], time.time()))
        mid = int(self.db.one("SELECT id FROM movies WHERE key=?", (key,))["id"])
        for t in (res["title_en"], res["title"]):                 # new files with this name find it (with its year only)
            n = P.norm(t or "")
            if n and res["year"]:
                self.db.x("INSERT OR IGNORE INTO movie_keys(key, movie_id) VALUES(?,?)", (f"movie:{n}:{res['year']}", mid))
        self.hub.movies._apply_tmdb(mid, res, d)
        return mid

    async def move(self, s: dict, tmdb_id: int, huge_id: int, how: str = "auto") -> str:
        """-> "done" (moved) | "twin" (the title already has this very file: removed instead)."""
        mid = await self.title_for(tmdb_id)
        twin = self.db.one("SELECT id FROM movie_sources WHERE movie_id=? AND size=? AND size>0 AND id!=? LIMIT 1",
                           (mid, int(s["size"] or 0), int(s["id"])))
        posts = getattr(self.hub, "vault_posts", None)
        if twin:
            self.db.x("INSERT OR REPLACE INTO dup_gone(ref, at) VALUES(?,?)", (s["ref"], time.time()))
            for r in self.db.q("SELECT chat_id, msg_id FROM vp_files WHERE source_id=?", (int(s["id"]),)):
                if posts is not None:
                    posts.to_trash(r["chat_id"], r["msg_id"])     # its copy in a storage is deleted with the trash
            self.db.x("DELETE FROM vp_files WHERE source_id=?", (int(s["id"]),))
            self.db.x("DELETE FROM vault_files WHERE ref=?", (f"src:{int(s['id'])}",))
            self.db.x("DELETE FROM movie_sources WHERE id=?", (int(s["id"]),))
            state = "twin"
        else:
            self.db.x("UPDATE movie_sources SET movie_id=? WHERE id=?", (mid, int(s["id"])))
            self.db.x("UPDATE vp_files SET movie_id=? WHERE source_id=?", (mid, int(s["id"])))   # who owns its copies now
            state = "done"
        self.db.x("INSERT OR REPLACE INTO hs_files(source_id,huge_id,state,movie_id,tmdb_id,cands,at) VALUES(?,?,?,?,?,?,?)",
                  (int(s["id"]), huge_id, state, mid, int(tmdb_id), how, time.time()))
        await asyncio.to_thread(self.hub.movies._refresh, {mid, huge_id})
        rs = getattr(self.hub, "restrict", None)
        if rs is not None:
            rs.refresh([mid])
        if posts is not None:
            posts.touch(mid)                                      # sent / rebuilt in every storage it belongs to
        return state

    # ------------------------------------------------------------------ a round
    async def round(self) -> dict:
        out = {"done": 0, "twins": 0, "ask": 0, "none": 0}
        if not self.on() or self.lock.locked() or self.hub.movies.tmdb() is None:
            return out
        async with self.lock:
            for s, hit, hid0 in await asyncio.to_thread(self._asked_by_name, 300):   # 2.51.4: the name already said it
                try:
                    res = await self.move(s, int(hit["tmdb_id"]), hid0, how="name")
                    out["twins" if res == "twin" else "done"] += 1
                except Exception as e:  # noqa: BLE001
                    log.info("split by name %s: %s", s.get("id"), e)
            huge = await asyncio.to_thread(self.find_huge)
            budget = PER_ROUND
            for hid in huge:
                if budget <= 0 or not self.on():
                    break
                h = self.db.one("SELECT title FROM movies WHERE id=?", (hid,))
                if not h:
                    continue
                srcs = await asyncio.to_thread(self.pending, hid, budget)
                budget -= len(srcs)
                near: dict[int, list[str]] = {}
                missing: dict[int, list[int]] = {}
                for s in srcs:
                    near[s["id"]] = await asyncio.to_thread(self._local_near, s)
                    if not near[s["id"]] and s["src"] == "grp":
                        missing.setdefault(int(s["chat_id"]), []).append(int(s["msg_id"]))
                for chat, mids in missing.items():
                    got = await self._remote_near(chat, mids)
                    for s in srcs:
                        if int(s["chat_id"]) == chat and not near[s["id"]]:
                            near[s["id"]] = got.get(int(s["msg_id"]), [])
                for s in srcs:
                    opts: list[dict] = []
                    for name, year in self.names(near[s["id"]], h["title"]):
                        try:
                            opts += await self.options(name, year)
                        except Exception as e:  # noqa: BLE001 - TMDB busy: this file next time
                            log.info("split tmdb %s: %s", name, e)
                    kind, pick = self.decide(minutes(s["duration"]), opts)
                    hit = self.by_name(s.get("name") or "", opts) if kind == "ask" else None
                    if hit:                                     # 2.51.4: the file's own name says which one
                        kind, pick = "done", [hit]
                    if kind == "done":
                        out["twins" if await self.move(s, pick[0]["tmdb_id"], hid) == "twin" else "done"] += 1
                    else:
                        self.db.x("INSERT OR REPLACE INTO hs_files(source_id,huge_id,state,cands,at) VALUES(?,?,?,?,?)",
                                  (int(s["id"]), hid, kind, json.dumps(pick, ensure_ascii=False), time.time()), mark_dirty=False)
                        out[kind] += 1
                    self.state = f"🧩 מפצל כותרים ענקיים: זוהו {out['done'] + out['twins']:,} · לבחירה {out['ask']:,}"
                await self._refresh_huge_posts(hid)
            self.state = ""
        if out["done"] or out["twins"] or out["ask"]:
            await self.banner()
        return out

    async def _refresh_huge_posts(self, hid: int) -> None:
        """The huge title's posts in the storages: their table of contents without the files that left."""
        posts = getattr(self.hub, "vault_posts", None)
        dd = getattr(self.hub, "dedupe", None)
        if posts is None or dd is None:
            return
        for r in self.db.q("SELECT DISTINCT tkey FROM vp_posts WHERE movie_id=?", (hid,)):
            t = posts.target(r["tkey"])
            if t is not None:
                try:
                    await dd._refresh_post(t, hid)
                except Exception as e:  # noqa: BLE001
                    log.info("huge post refresh %s/%s: %s", r["tkey"], hid, e)

    # ------------------------------------------------------------------ 5. the live choice in 📣
    def counts(self) -> dict:
        rows = {r["state"]: int(r["n"]) for r in self.db.q("SELECT state, COUNT(*) n FROM hs_files GROUP BY state")}
        left = self.db.one("SELECT COALESCE(SUM(n_sources),0) n FROM movies WHERE id IN (SELECT movie_id FROM hs_titles)")["n"]
        return {"done": rows.get("done", 0), "twins": rows.get("twin", 0), "ask": rows.get("ask", 0), "none": rows.get("none", 0),
                "skip": rows.get("skip", 0), "left": int(left or 0)}

    def next_ask(self) -> dict | None:
        r = self.db.one("SELECT h.*, s.name, s.duration, s.size, m.title huge FROM hs_files h JOIN movie_sources s ON s.id=h.source_id "
                        "LEFT JOIN movies m ON m.id=h.huge_id WHERE h.state='ask' ORDER BY h.at LIMIT 1")
        return dict(r) if r else None

    def render(self) -> tuple[str, dict | None]:
        c = self.counts()
        head = (f"🧩 פיצול כותרים ענקיים\nזוהו {c['done']:,} קבצים · כפולים שהוסרו {c['twins']:,} · "
                f"לא זוהו {c['none']:,} · נשארו בכותרים הענקיים {c['left']:,}")
        a = self.next_ask()
        if not a:
            return head + "\n\n✅ אין קבצים שמחכים לבחירה.", None
        opts = json.loads(a["cands"] or "[]")
        fm = minutes(a["duration"])
        lines = [head, "", f"❓ איזה סרט זה? (נשארו {c['ask']:,} לבחירה)",
                 f"📁 {(a['name'] or '')[:80]}" + (f" · {fm:g} דק׳" if fm else "") + f"\nמתוך: {(a['huge'] or '')[:40]}", ""]
        kb = []
        for i, o in enumerate(opts[:2]):
            rt = f" · {o['runtime']} דק׳" if o.get("runtime") else ""
            lines.append(f"{'אב'[i]}. {o['title']} ({o['year'] or '?'}){rt}")
            kb.append([{"text": f"{'אב'[i]}. {o['title'][:28]} ({o['year'] or '?'})", "callback_data": f"hs:p:{a['source_id']}:{i}"}])
        kb.append([{"text": "▶️ לצפות בקובץ", "callback_data": f"hs:w:{a['source_id']}"},      # 2.51.4
                   {"text": "✍️ לכתוב שם", "callback_data": f"hs:t:{a['source_id']}"}])
        kb.append([{"text": "⏭ אף אחד מהם", "callback_data": f"hs:n:{a['source_id']}"}])
        return "\n".join(lines), {"inline_keyboard": kb}

    # ------------------------------------------------------------------ 2.51.4: watch the file, or type its name
    async def search_name(self, text: str) -> list[dict]:
        """A typed name (with a year, if one is in it) -> up to 4 TMDB movies: tmdb_id, title, year, runtime, poster, and the
        catalog title it already is (mid, how many files)."""
        from .movies.tmdb import _year_of
        tm = self.hub.movies.tmdb()
        if tm is None:
            return []
        m = re.search(r"\b(19\d\d|20\d\d)\b", text or "")
        year = int(m.group(1)) if m else 0
        title = re.sub(r"[\(\[]?\b(19\d\d|20\d\d)\b[\)\]]?", " ", text or "").strip(" -·") or text
        out: list[dict] = []
        for y in ([year, 0] if year else [0]):
            data = await tm.get("/search/movie", query=title, language="he-IL", include_adult="true", **({"year": y} if y else {}))
            for res in (data.get("results") or [])[:6]:
                if all(o["tmdb_id"] != int(res["id"]) for o in out):
                    out.append({"tmdb_id": int(res["id"]), "title": res.get("title") or res.get("original_title") or "",
                                "orig": res.get("original_title") or "", "year": _year_of(res), "poster": res.get("poster_path") or ""})
            if out:
                break
        out = out[:4]
        for o in out:
            o["runtime"] = await self.runtime(o["tmdb_id"])
            r = self.db.one("SELECT id, n_sources FROM movies WHERE tmdb_id=? AND type='movie' AND hidden=0 ORDER BY n_sources DESC "
                            "LIMIT 1", (o["tmdb_id"],))
            o["mid"], o["files"] = (int(r["id"]), int(r["n_sources"] or 0)) if r else (0, 0)
        return out

    async def on_name(self, uid: int, chat: int, sid: int, text: str) -> None:
        """The admin typed the file's name: the movies it can be, each with its poster and whether it is in the catalog."""
        tg = self.hub.tg
        h = self.db.one("SELECT * FROM hs_files WHERE source_id=?", (sid,))
        if not h:
            await tg.send_message(chat, "הקובץ הזה כבר טופל.")
            return
        try:
            res = await self.search_name(text)
        except Exception as e:  # noqa: BLE001
            await tg.send_message(chat, f"❌ החיפוש ב-TMDB נכשל: {str(e)[:120]}")
            return
        s = self.db.one("SELECT duration FROM movie_sources WHERE id=?", (sid,))
        fm = minutes(s["duration"]) if s else 0
        if not res:
            await tg.send_message(chat, f"🔎 לא מצאתי ב-TMDB סרט בשם \"{text[:60]}\". אפשר לנסות שם אחר, באנגלית או עם שנה.",
                                  reply_markup={"inline_keyboard": [[{"text": "✍️ שם אחר", "callback_data": f"hs:t:{sid}"},
                                                                     {"text": "⏭ ביטול", "callback_data": f"hs:x:{sid}"}]]})
            return
        from .movies.tmdb import img
        for o in res:
            cap = (f"🎬 {o['title']}" + (f" / {o['orig']}" if o["orig"] and o["orig"] != o["title"] else "") + f" ({o['year'] or '?'})"
                   + (f"\n⏱ {o['runtime']} דק׳" + (f" · הקובץ {fm:g} דק׳" if fm else "") if o["runtime"] else "")
                   + (f"\n✅ כבר בקטלוג ({o['files']} קבצים): הקובץ יצטרף אליו" if o["mid"] else "\n🆕 עוד לא בקטלוג: ייווצר מ-TMDB"))
            kb = {"inline_keyboard": [[{"text": "✅ זה הסרט", "callback_data": f"hs:c:{sid}:{o['tmdb_id']}"}]]}
            sent = False
            if o["poster"]:
                try:
                    await tg.call("sendPhoto", chat_id=chat, photo=img(o["poster"]), caption=cap[:1000], reply_markup=kb)
                    sent = True
                except Exception as e:  # noqa: BLE001
                    log.info("poster %s: %s", o["tmdb_id"], e)
            if not sent:
                await tg.send_message(chat, cap, reply_markup=kb)
        await tg.send_message(chat, "בחר את הסרט הנכון, או:", reply_markup={"inline_keyboard": [[
            {"text": "✍️ שם אחר", "callback_data": f"hs:t:{sid}"}, {"text": "⏭ ביטול", "callback_data": f"hs:x:{sid}"}]]})

    async def banner(self) -> None:
        v = getattr(self.hub, "vault", None)
        if v is None or not v.ready():
            return
        text, kb = self.render()
        try:
            await v.news(text, key="hsplit", markup=kb)
        except Exception as e:  # noqa: BLE001
            log.info("split banner: %s", e)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט.")
            return
        p = data.split(":")
        sid = int(p[2]) if len(p) > 2 and p[2].isdigit() else 0
        bot = getattr(self.hub, "bot_ref", None)
        if p[1] == "w":                                           # 2.51.4: the file itself, to watch and check
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="▶️ שולח לך את הקובץ")
            try:
                await self.hub.movies.send(sid, uid)
            except Exception as e:  # noqa: BLE001
                await tg.send_message(uid, f"❌ לא הצלחתי לשלוח את הקובץ: {str(e)[:150]}")
            return
        if p[1] == "t":                                           # 2.51.4: the admin types the name
            if bot is not None:
                bot.pending[uid] = f"hs_name:{sid}"
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            await tg.send_message(uid, "✍️ כתוב את שם הסרט (בעברית או באנגלית, ואפשר עם שנה), ואחפש אותו ב-TMDB.")
            return
        if p[1] == "x":
            if bot is not None and bot.pending.get(uid, "").startswith("hs_name:"):
                bot.pending.pop(uid, None)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="בוטל")
            return
        if p[1] == "c" and len(p) > 3 and p[3].isdigit():         # 2.51.4: one of the typed name's results
            s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (sid,))
            h2 = self.db.one("SELECT * FROM hs_files WHERE source_id=?", (sid,))
            if not s or not h2:
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="כבר טופל")
                return
            res = await self.move(dict(s), int(p[3]), int(h2["huge_id"]), how="admin")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="✅ חובר")
            mid = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (sid,))
            row = self.db.one("SELECT title, year FROM movies WHERE id=?", (int(mid["movie_id"]),)) if mid else None
            await tg.send_message(uid, (f"✅ הקובץ חובר ל-{row['title']} ({row['year'] or '?'})." if row else "✅ חובר.")
                                  + (" זה היה עותק כפול של קובץ שכבר יש, אז הוא יצא מהקטלוג." if res == "twin" else ""))
            await self.banner()
            return
        h = self.db.one("SELECT * FROM hs_files WHERE source_id=? AND state='ask'", (sid,))
        if not h:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="כבר טופל")
        elif p[1] == "p" and len(p) > 3 and p[3].isdigit():
            opts = json.loads(h["cands"] or "[]")
            i = int(p[3])
            s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (sid,))
            if s and i < len(opts):
                await self.move(dict(s), opts[i]["tmdb_id"], int(h["huge_id"]), how="admin")
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"✅ {opts[i]['title'][:40]}")
            else:
                await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        else:
            self.db.x("UPDATE hs_files SET state='skip', at=? WHERE source_id=?", (time.time(), sid))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="⏭ נשאר בכותר הענק")
        await self.banner()

    async def loop(self) -> None:
        await asyncio.sleep(180)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("split: %s", e)
            await asyncio.sleep(EVERY)
