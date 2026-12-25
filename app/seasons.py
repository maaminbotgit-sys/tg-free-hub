"""2.43.0 series_complete: every series knows, season by season, how many episodes it has out of how many there are.

* TMDB says how many episodes each season has (movie_extra.seasons) and which episode was on the air last (last_aired):
  a season that is still being shown needs only the episodes that were shown; a season that wasn't shown yet needs none.
  When the last aired episode isn't known yet (titles enriched before 2.43.0), the last season needs only the episodes up
  to the highest one we have, and the details are asked again from TMDB in the background, 50 at a time.
* The status is kept in series_status (full / missing / unknown) and worked out again when a title gets new files.
* A season that is still on the air never makes a series "missing" (this week's episode may simply not be in yet): such
  a series is shown, sent and told like a whole one. Its late episodes are not re-sorted in the storages every week;
  when the season ends (TMDB: a later season started, the series ended, or every episode of the season was shown) the
  bot sends the season again in one block, the episodes in order (vp_resort -> Relayout).
* hide (series_complete on): a series with a missing episode is not shown - not in the lists, not in search - until it
  is whole. Searching for it in the bot shows why, season by season, with 👁 show anyway (for that user only), 🔄 check
  again and 🔎 other results; in the app the search shows it the same way. An admin can show it to everyone (🌍), for a
  series that TMDB numbers differently.
"""
from __future__ import annotations

import json
import logging
import time

from . import features

log = logging.getLogger("hub.seasons")

KEY = "series_complete"
SCHEMA = """
CREATE TABLE IF NOT EXISTS series_status(
  movie_id INTEGER PRIMARY KEY, state TEXT NOT NULL, have INTEGER NOT NULL DEFAULT 0, need INTEGER NOT NULL DEFAULT 0,
  detail TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, airing INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_series_state ON series_status(state);
CREATE TABLE IF NOT EXISTS series_reveal(user_id INTEGER NOT NULL, movie_id INTEGER NOT NULL, at REAL NOT NULL,
  PRIMARY KEY(user_id, movie_id));
CREATE TABLE IF NOT EXISTS series_force(movie_id INTEGER PRIMARY KEY, by INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL);
"""
REFETCH = 50


class Seasons:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(series_status)")}
            if "airing" not in cols:
                self.db.conn.execute("ALTER TABLE series_status ADD COLUMN airing INTEGER NOT NULL DEFAULT 0")
            self.db.conn.commit()
        self._hidden: tuple[int, frozenset] | None = None
        self._reveal: tuple[int, dict] | None = None
        if not self.db.meta_get("seasons:on", ""):              # the switch as it is now (only a later change counts)
            self.db.meta_set("seasons:on", "1" if self.on() else "0")

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ working it out
    def _extra(self, mid: int) -> dict:
        r = self.db.one("SELECT data FROM movie_extra WHERE movie_id=?", (int(mid),))
        try:
            return json.loads(r["data"]) if r else {}
        except ValueError:
            return {}

    def compute(self, mid: int) -> dict:
        """-> {state, have, need, seasons: [{n, have, need, total, missing: [...]}]} (state: full / missing / unknown)."""
        x = self._extra(mid)
        tm = [s for s in (x.get("seasons") or []) if int(s.get("n") or 0) > 0 and int(s.get("episodes") or 0) > 0]
        if not tm:
            return {"state": "unknown", "have": 0, "need": 0, "seasons": []}
        have: dict[int, set] = {}
        for r in self.db.q("SELECT season, episode FROM movie_sources WHERE movie_id=? AND episode>0", (int(mid),)):
            have.setdefault(int(r["season"] or 0), set()).add(int(r["episode"]))
        la = x.get("last_aired") or {}
        la_s, la_e = int(la.get("s") or 0), int(la.get("e") or 0)
        ended = (x.get("status") or "") in ("Ended", "Canceled")
        last_n = max(int(s["n"]) for s in tm)
        out, h_all, n_all = [], 0, 0
        for s in sorted(tm, key=lambda s: int(s["n"])):
            n, total = int(s["n"]), int(s["episodes"])
            got = have.get(n, set())
            airing = False
            if la_s:
                if n > la_s:
                    continue                                    # not on the air yet
                need = min(total, la_e) if n == la_s and la_e else total
                airing = n == la_s and not ended and la_e < total
            elif n == last_n and not ended:
                need = min(total, max(got) if got else total)     # maybe still on the air: up to what we have
                airing = need < total
            else:
                need = total
            if need <= 0:
                continue
            miss = [e for e in range(1, need + 1) if e not in got]
            h = need - len(miss)
            out.append({"n": n, "have": h, "need": need, "total": total, "missing": miss[:40], "n_missing": len(miss),
                        "airing": airing})
            h_all += h
            n_all += need
        if not out:
            return {"state": "unknown", "have": 0, "need": 0, "seasons": [], "airing": False}
        state = "full" if all(not s["n_missing"] or s["airing"] for s in out) else "missing"   # an airing season: never "missing"
        return {"state": state, "have": h_all, "need": n_all, "seasons": out, "airing": any(s["airing"] for s in out)}

    def refresh(self, ids) -> int:
        """Work the status out again for these titles (series only). -> how many changed."""
        ids = [int(i) for i in ids if i]
        changed = 0
        flipped: list[int] = []
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            for r in self.db.q(f"SELECT id FROM movies WHERE type='series' AND id IN ({','.join('?' * len(part))})", tuple(part)):
                mid = int(r["id"])
                c = self.compute(mid)
                old = self.db.one("SELECT state, have, need, airing FROM series_status WHERE movie_id=?", (mid,))
                self.db.x("INSERT OR REPLACE INTO series_status(movie_id,state,have,need,detail,at,airing) VALUES(?,?,?,?,?,?,?)",
                          (mid, c["state"], c["have"], c["need"], json.dumps(c["seasons"], ensure_ascii=False), time.time(),
                           1 if c.get("airing") else 0), mark_dirty=False)
                if not old or old["state"] != c["state"]:
                    changed += 1
                    flipped.append(mid)
                if old and old["airing"] and not c.get("airing"):
                    self.season_ended(mid)
        if changed:
            self.changed(flipped)
        return changed

    def refresh_all(self) -> int:
        return self.refresh([r["id"] for r in self.db.q("SELECT id FROM movies WHERE type='series' AND hidden=0")])

    async def refetch(self, limit: int = REFETCH) -> int:
        """Series whose TMDB details were kept before 2.43.0 (no last aired episode): asked again, a few at a time."""
        p = getattr(self.hub.movies, "personal", None)
        if p is None or self.hub.movies.tmdb() is None:
            return 0
        rows = self.db.q("SELECT m.id FROM movies m JOIN movie_extra e ON e.movie_id=m.id WHERE m.type='series' AND m.hidden=0 "
                         "AND m.tmdb_id>0 AND (e.data NOT LIKE '%\"last_aired\"%' OR (m.id IN (SELECT movie_id FROM series_status "
                         "WHERE airing=1) AND e.fetched<?)) LIMIT ?", (time.time() - 20 * 3600, int(limit)))
        # (a season on the air: TMDB is asked again every day, so the end of the season is seen in time)
        n = 0
        for r in rows:
            try:
                await p.extra(int(r["id"]), force=True)
                n += 1
            except Exception as e:  # noqa: BLE001
                log.info("series refetch %s: %s", r["id"], e)
        if n:
            self.refresh([r["id"] for r in rows])
        return n

    def airing(self, mid: int) -> bool:
        r = self.db.one("SELECT airing FROM series_status WHERE movie_id=?", (int(mid),))
        return bool(r and r["airing"])

    def season_ended(self, mid: int) -> int:
        """The season that was on the air is over: its posts in every storage are sent again in order (one block)."""
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not hasattr(posts, "mark_resort"):
            return 0
        n = 0
        for r in self.db.q("SELECT tkey FROM vp_posts WHERE movie_id=?", (int(mid),)):
            posts.mark_resort(r["tkey"], int(mid))
            n += 1
        return n

    def status(self, mid: int) -> dict | None:
        r = self.db.one("SELECT * FROM series_status WHERE movie_id=?", (int(mid),))
        if not r:
            return None
        return {"state": r["state"], "have": r["have"], "need": r["need"], "seasons": json.loads(r["detail"] or "[]"),
                "forced": bool(self.db.one("SELECT 1 FROM series_force WHERE movie_id=?", (int(mid),))),
                "airing": bool(r["airing"])}

    # ------------------------------------------------------------------ hiding
    def changed(self, ids=None) -> None:
        """What is hidden changed. ids: only these titles (they reach the phones' catalog as changes); None: everything
        (the switch itself) - the phones take the catalog again."""
        self._hidden = None
        self._reveal = None
        rs = getattr(self.hub, "restrict", None)
        if ids is None:
            if rs is not None:
                rs.changed()
            return
        if rs is not None:
            rs.soft_changed()
        ids = [int(i) for i in ids]
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            self.db.x(f"UPDATE movies SET changed=? WHERE id IN ({','.join('?' * len(part))})", (time.time(), *part), mark_dirty=False)

    def hidden_ids(self) -> frozenset:
        """Series with a missing episode that nobody forced to show (empty when the switch is off)."""
        on = self.on()
        if self.db.meta_get("seasons:on", "") != ("1" if on else "0"):   # the switch itself changed: everything again
            self.db.meta_set("seasons:on", "1" if on else "0")
            self._hidden = None
            rs = getattr(self.hub, "restrict", None)
            if rs is not None:
                rs.changed()
        if not on:
            return frozenset()
        hit = self._hidden
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        ids = frozenset(int(r["movie_id"]) for r in self.db.q(
            "SELECT movie_id FROM series_status WHERE state='missing' AND movie_id NOT IN (SELECT movie_id FROM series_force)"))
        self._hidden = (time.monotonic(), ids)
        return ids

    def revealed(self, uid: int) -> frozenset:
        hit = self._reveal
        if not hit or time.monotonic() - hit[0] > 60:
            d: dict[int, set] = {}
            for r in self.db.q("SELECT user_id, movie_id FROM series_reveal"):
                d.setdefault(int(r["user_id"]), set()).add(int(r["movie_id"]))
            self._reveal = hit = (time.monotonic(), {k: frozenset(v) for k, v in d.items()})
        return hit[1].get(int(uid or 0), frozenset())

    def hidden_for(self, uid: int) -> frozenset:
        h = self.hidden_ids()
        return h - self.revealed(uid) if h else h

    def reveal(self, uid: int, mid: int) -> None:
        self.db.x("INSERT OR REPLACE INTO series_reveal(user_id,movie_id,at) VALUES(?,?,?)", (int(uid), int(mid), time.time()))
        self.changed([mid])

    def force(self, mid: int, by: int, show: bool = True) -> None:
        if show:
            self.db.x("INSERT OR REPLACE INTO series_force(movie_id,by,at) VALUES(?,?,?)", (int(mid), int(by), time.time()))
        else:
            self.db.x("DELETE FROM series_force WHERE movie_id=?", (int(mid),))
        self.changed([mid])

    def matches(self, q: str, uid: int, limit: int = 5) -> list[dict]:
        """Hidden series (for this user) whose name matches a search: shown with the reason instead of not at all."""
        from .movies import parse as P
        hid = self.hidden_for(uid)
        n = P.norm(q or "")
        if not hid or len(n) < 2:
            return []
        out = []
        ids = sorted(hid)
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for r in self.db.q(f"SELECT id, title, title_en, orig_title, year FROM movies WHERE id IN ({','.join('?' * len(part))})",
                               tuple(part)):
                names = [P.norm(x or "") for x in (r["title"], r["title_en"], r["orig_title"])]
                if any(n in x or (x and x in n) for x in names if x):
                    out.append({"id": int(r["id"]), "title": r["title"], "title_en": r["title_en"] or "", "year": r["year"] or 0})
        out.sort(key=lambda d: (P.norm(d["title"]) != n, len(d["title"])))
        return out[:limit]

    # ------------------------------------------------------------------ how it reads
    @staticmethod
    def season_lines(st: dict, limit: int = 12) -> list[str]:
        lines = []
        for s in st.get("seasons", [])[:limit]:
            ok = not s["n_missing"]
            if s.get("airing"):                                 # still on the air
                line = f"📡 עונה {s['n']}: יש {s['have']} מתוך {s['need']} ששודרו (מתוך {s['total']})"
            else:
                line = f"{'✅' if ok else '❌'} עונה {s['n']}: יש {s['have']} מתוך {s['need']}"
            if not ok:
                miss = s["missing"]
                shown = ", ".join(str(e) for e in miss[:8]) + ("…" if s["n_missing"] > 8 else "")
                line += f" · חסרים: {shown}"
            lines.append(line)
        more = len(st.get("seasons", [])) - limit
        if more > 0:
            lines.append(f"ועוד {more} עונות")
        return lines

    def card_text(self, mid: int) -> str:
        m = self.db.one("SELECT title, title_en, year FROM movies WHERE id=?", (int(mid),))
        st = self.status(mid) or {"seasons": [], "have": 0, "need": 0}
        head = f"📺 {m['title']}" + (f" ({m['year']})" if m and m["year"] else "") if m else "📺"
        miss = sum(s["n_missing"] for s in st.get("seasons", []) if not s.get("airing"))
        why = "❌ הסדרה לא מוצגת, כי " + ("חסר פרק אחד" if miss == 1 else f"חסרים {miss} פרקים")
        lines = [head]
        if m and m["title_en"] and m["title_en"] != m["title"]:
            lines.append(m["title_en"])
        lines += ["", why, "מוצגות רק סדרות מלאות.", ""] + self.season_lines(st)
        return "\n".join(lines)

    def card_keyboard(self, mid: int, uid: int, more: bool = True) -> dict:
        rows = [[{"text": "👁 להציג בכל זאת", "callback_data": f"sx:show:{mid}"}],
                [{"text": "🔄 לבדוק שוב", "callback_data": f"sx:chk:{mid}"}]]
        if more:
            rows.append([{"text": "🔎 לא זה? תוצאות נוספות", "callback_data": f"sx:more:{mid}"}])
        if self.hub.is_admin(uid):
            rows.append([{"text": "🌍 להציג לכולם", "callback_data": f"sx:all:{mid}"}])
        return {"inline_keyboard": rows}

    def admin_list(self, page: int = 0, per: int = 10) -> tuple[list[dict], int]:
        n = self.db.one("SELECT COUNT(*) c FROM series_status s JOIN movies m ON m.id=s.movie_id WHERE s.state='missing' "
                        "AND m.hidden=0")["c"]
        rows = [dict(r) for r in self.db.q(
            "SELECT s.movie_id, s.have, s.need, m.title, m.year, (SELECT 1 FROM series_force f WHERE f.movie_id=s.movie_id) forced "
            "FROM series_status s JOIN movies m ON m.id=s.movie_id WHERE s.state='missing' AND m.hidden=0 "
            "ORDER BY (s.need - s.have), m.title LIMIT ? OFFSET ?", (per, page * per))]
        return rows, int(n or 0)

    # ------------------------------------------------------------------ the loop
    async def loop(self) -> None:
        import asyncio
        await asyncio.sleep(150)
        while True:
            try:
                if self.db.meta_get("seasons:day", "") != features.today():
                    self.db.meta_set("seasons:day", features.today())
                    await asyncio.to_thread(self.refresh_all)
                await self.refetch()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("seasons: %s", e)
            await asyncio.sleep(900)
