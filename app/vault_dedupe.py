"""2.40.0 vault_smart_dedupe and caption_links_clean in every storage target (the storage group, genre groups and
channels, the owner's group, the adult vault, the storage channel's stream).

Before sending (filter_twins): a file whose twin (app/dup_ident.py) is already under the same post in the same target,
or is about to be sent with it, is not sent. Its source stays in the catalog as a backup (when the first group goes
away); it is written in vp_twins and counts as "placed" from then on.

The sweep (one runner per target, all at the same time, and at the same time as the sending runners): post after post,
the twins that were already sent are deleted (the copy with the fuller name stays), the post and its table of
contents are brought up to date, and what was deleted is written in dd_log. Deleting: the bot first (deleteMessages,
100 at a time); when Telegram refuses (an old message), the account that owns the group deletes them. The sweep goes on
from where it stopped (meta dd:sweep:<tkey>), also after a restart or an update, and starts again once a day.
The title lock (TitlePosts._lock_for) is shared with the sending runner, so the post and its table of contents are
never edited by both at once. Deleting has its own pace and never takes from the sending pace.

Captions: a file in a target whose caption has a link (a URL, t.me, an @username, or a hidden link on the movie's
name) gets the same caption without the link, as plain text (caption_clean.strip_links). The account reads the
captions (100 messages a request); the bot edits its own messages and the account edits its own. Without an
account, the captions the bot wrote itself are checked from the database. vp_capfix: captions to write later (files
that were copied in a batch, without a caption).
Nothing is ever deleted or edited in the groups the files came from. The last copy of a file is never deleted.
"""
from __future__ import annotations

import asyncio
import html
import logging
import time

from . import dup_ident as D
from . import features
from .caption_clean import has_links, strip_links
from .telegram import TGError

log = logging.getLogger("vault.dedupe")

KEY = "vault_smart_dedupe"
CAP_KEY = "caption_links_clean"
SCHEMA = """
CREATE TABLE IF NOT EXISTS vp_twins(            -- a source that is not sent to a target: its twin is there
  tkey TEXT NOT NULL, source_id INTEGER NOT NULL, twin_of INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL, PRIMARY KEY(tkey, source_id)
);
CREATE TABLE IF NOT EXISTS dd_log(              -- copies that the sweep deleted
  id INTEGER PRIMARY KEY AUTOINCREMENT, tkey TEXT NOT NULL, chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL,
  source_id INTEGER NOT NULL, kept_msg INTEGER NOT NULL DEFAULT 0, name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '', at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS vp_capfix(           -- captions to write (a batch copy has none; a link to take out)
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, caption TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0,
  by_acct TEXT NOT NULL DEFAULT 'bot', PRIMARY KEY(chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_vptw_t ON vp_twins(tkey);
CREATE TABLE IF NOT EXISTS sample_sources(      -- 2.40.4: a short cut of a movie (sample / trailer), found by its length only
  source_id INTEGER PRIMARY KEY, movie_id INTEGER NOT NULL, at REAL NOT NULL
);
"""
SAMPLE_KEY = "samples_by_length"
SAMPLE_MAX = 0.10           # shorter than a tenth of the movie (TMDB's length)...
FULL_MIN = 0.60             # ...while another copy of the same movie is at least 60% of it
START = -(10 ** 15)                               # posts of collections have negative ids
ROUND_POSTS = 40
REASON_HE = {"doc": "אותו קובץ בטלגרם", "name_size": "אותו שם ואותו גודל", "size_fuzzy": "אותו גודל, שם דומה או חסר",
             "sample": "קטע קצר מהסרט (דוגמית או טריילר)"}


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def hsize(n: int) -> str:
    n = int(n or 0)
    if n >= 1 << 30:
        return f"{n / (1 << 30):.2f}GB"
    return f"{n / (1 << 20):.1f}MB"


class Dedupe:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._runners: dict[str, asyncio.Task] = {}
        self._cap_task: asyncio.Task | None = None
        self._edit_last: dict[int, float] = {}
        self._bot_uid = 0
        self.sleep = asyncio.sleep

    # ------------------------------------------------------------------ switches
    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    @staticmethod
    def captions_on() -> bool:
        return features.on(CAP_KEY)

    @staticmethod
    def threshold() -> float:
        try:
            return max(0.3, min(1.0, float(features.cfg(KEY, "similar", 60) or 60) / 100))
        except (TypeError, ValueError):
            return D.DEFAULT_THRESHOLD

    # ------------------------------------------------------------------ what a source is
    def metas(self, source_ids) -> dict[int, dict]:
        """source id -> {id, movie_id, name, size, duration, season, episode, part, doc, uid, width, height}."""
        ids = [int(i) for i in source_ids]
        out: dict[int, dict] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            if not part:
                continue
            for r in self.db.q(f"SELECT * FROM movie_sources WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
                out[int(r["id"])] = {"id": int(r["id"]), "movie_id": r["movie_id"], "name": r["name"] or "", "size": r["size"] or 0,
                                     "duration": r["duration"] or 0, "season": r["season"] or 0, "episode": r["episode"] or 0,
                                     "part": r["part"] or 0, "quality": r["quality"] or "", "src": r["src"], "chat_id": r["chat_id"],
                                     "msg_id_src": r["msg_id"], "file_row": r["file_row"] or 0, "doc": 0, "uid": "", "width": 0,
                                     "height": 0}
        by_chat: dict[int, dict[int, list[dict]]] = {}      # 2.40.6: chat -> message -> its files (was: all files, again and again)
        for m in out.values():
            if m["src"] == "grp" and m["chat_id"] and m["msg_id_src"]:
                by_chat.setdefault(int(m["chat_id"]), {}).setdefault(int(m["msg_id_src"]), []).append(m)
        with self.db._lock:
            cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(tg_messages)").fetchall()}
        if {"doc_id", "width", "height"} <= cols:
            for chat, msgs in by_chat.items():
                mids = list(msgs)
                for i in range(0, len(mids), 500):
                    part = mids[i:i + 500]
                    got = {int(r["msg_id"]): r for r in self.db.q(
                        f"SELECT msg_id, doc_id, width, height FROM tg_messages WHERE chat_id=? AND msg_id IN "
                        f"({','.join('?' * len(part))})", (chat, *part))}
                    miss = [x for x in part if x not in got]
                    if miss:                                       # 2.41.0: placed copies keep these in src_keep
                        for r in self.db.q(f"SELECT msg_id, doc AS doc_id, w AS width, h AS height FROM src_keep WHERE "
                                           f"chat_id=? AND msg_id IN ({','.join('?' * len(miss))})", (chat, *miss)):
                            got[int(r["msg_id"])] = r
                    for mid_, r in got.items():
                        for m in msgs.get(mid_, ()):
                            m["doc"], m["width"], m["height"] = int(r["doc_id"] or 0), int(r["width"] or 0), int(r["height"] or 0)
        by_file: dict[int, list[dict]] = {}
        for m in out.values():
            if m["file_row"]:
                by_file.setdefault(int(m["file_row"]), []).append(m)
        rows_f = list(by_file)
        for i in range(0, len(rows_f), 500):
            part = rows_f[i:i + 500]
            for r in self.db.q(f"SELECT id, file_unique_id FROM files WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
                for m in by_file.get(int(r["id"]), ()):
                    m["uid"] = r["file_unique_id"] or ""
        return out

    def quality_of(self, s: dict) -> str:
        """2.40.0: the label shows the quality the video really has (its pixels), not what the name or caption claim."""
        if not features.on("quality_real"):
            return s.get("quality") or ""
        w, h = s.get("width"), s.get("height")
        src_msg = s.get("msg_id_src", s.get("msg_id"))
        if not (w or h) and s.get("src") == "grp" and s.get("chat_id") and src_msg:
            try:
                r = self.db.one("SELECT width, height FROM tg_messages WHERE chat_id=? AND msg_id=?", (s["chat_id"], src_msg))
            except Exception:  # noqa: BLE001 - an old database without the columns
                r = None
            if not r:                                              # 2.41.0: src_keep
                r = self.db.one("SELECT w AS width, h AS height FROM src_keep WHERE chat_id=? AND msg_id=?", (s["chat_id"], src_msg))
            if r:
                w, h = r["width"], r["height"]
        return D.quality_from_dims(w, h) or (s.get("quality") or "")

    def twins(self, tkey: str) -> set[int]:
        return {int(r["source_id"]) for r in self.db.q_side("SELECT source_id FROM vp_twins WHERE tkey=?", (tkey,))}

    def twins_among(self, tkey: str, sids) -> set[int]:
        """The twins of one title (only its own sources are looked up)."""
        ids = [int(i) for i in sids]
        out: set[int] = set()
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            if part:
                out |= {int(r["source_id"]) for r in self.db.q(
                    f"SELECT source_id FROM vp_twins WHERE tkey=? AND source_id IN ({','.join('?' * len(part))})", (tkey, *part))}
        return out

    def record_twin(self, tkey: str, sid: int, twin_of: int, why: str) -> None:
        self.db.x("INSERT OR REPLACE INTO vp_twins(tkey,source_id,twin_of,reason,at) VALUES(?,?,?,?,?)",
                  (tkey, int(sid), int(twin_of), why, time.time()), mark_dirty=False)

    # ------------------------------------------------------------------ samples and trailers, by length only (2.40.4)
    def samples_among(self, movie_ids) -> set[int]:
        """Sources that are a sample / trailer of a MOVIE: shorter than a tenth of its length on TMDB, while the same
        movie has a full-length copy. Never by the name (names are often wrong), never in a series (real episodes can
        be 7 minutes), never when the length on TMDB or the file's length is unknown, never the only copy."""
        if not features.on(SAMPLE_KEY):
            return set()
        out: set[int] = set()
        for mid in {int(m) for m in movie_ids}:
            m = self.db.one("SELECT type, runtime FROM movies WHERE id=?", (mid,)) if self._col("movies", "runtime") else None
            if not m or m["type"] != "movie" or not (m["runtime"] or 0):
                continue
            full_len = int(m["runtime"]) * 60
            srcs = self.db.q("SELECT id, duration FROM movie_sources WHERE movie_id=?", (mid,))
            if not any((s["duration"] or 0) >= full_len * FULL_MIN for s in srcs):
                continue
            for s in srcs:
                d = s["duration"] or 0
                if 0 < d < full_len * SAMPLE_MAX:
                    out.add(int(s["id"]))
        if out:
            with self.db.batch():
                for sid in out:
                    r = self.db.one("SELECT movie_id FROM movie_sources WHERE id=?", (sid,))
                    self.db.x("INSERT OR IGNORE INTO sample_sources(source_id,movie_id,at) VALUES(?,?,?)",
                              (sid, int(r["movie_id"]) if r else 0, time.time()), mark_dirty=False)
        return out

    def _col(self, table: str, col: str) -> bool:
        cache = self.__dict__.setdefault("_cols", {})
        if table not in cache:
            cache[table] = {r[1] for r in self.db.conn.execute(f"PRAGMA table_info({table})").fetchall()}
        return col in cache[table]

    def samples(self) -> set[int]:
        return {int(r["source_id"]) for r in self.db.q_side("SELECT source_id FROM sample_sources")}

    # ------------------------------------------------------------------ before sending
    def filter_twins(self, t: dict, pid: int, todo: list[dict]) -> list[dict]:
        """The files that should really be sent under this post (twins of what is there, or of each other, are not)."""
        if not self.on() or not todo:
            return todo
        tkey = t["key"]
        placed_rows = self.db.q("SELECT source_id, msg_id, added FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))
        m_placed = self.metas([r["source_id"] for r in placed_rows])
        placed = []
        for r in placed_rows:
            m = m_placed.get(int(r["source_id"]))
            if m:
                placed.append({**m, "msg_id": r["msg_id"], "added": r["added"]})
        m_todo = self.metas([s["id"] for s in todo])
        thr = self.threshold()
        cands = [m_todo[s["id"]] for s in todo if s["id"] in m_todo]
        cands.sort(key=lambda m: -D.richness(m))                 # among twins that both wait, the fuller name is sent
        keep: list[dict] = []
        skipped = set()
        pool = D.Pool(placed, thr)
        for c in cands:
            other, why = pool.twin_of(c)
            if other is not None:
                self.record_twin(tkey, c["id"], other["id"], why)
                skipped.add(c["id"])
                continue
            keep.append(c)
            pool.add(c)
        return [s for s in todo if s["id"] not in skipped]

    def unique(self, t: dict, srcs: list[dict], prefer: set | None = None) -> list[dict]:
        """A whole block that is sent again (a stream target): twins inside the list itself are left out. A file that is
        already there (prefer) stays, so a new twin never makes the block go out again."""
        if not self.on() or len(srcs) < 2:
            return srcs
        metas = self.metas([s["id"] for s in srcs])
        thr = self.threshold()
        prefer = prefer or set()
        cands = sorted((metas[s["id"]] for s in srcs if s["id"] in metas),
                       key=lambda m: (m["id"] not in prefer, -D.richness(m)))
        keep: list[dict] = []
        skipped = set()
        pool = D.Pool([], thr)
        for c in cands:
            other, why = pool.twin_of(c)
            if other is not None:
                self.record_twin(t["key"], c["id"], other["id"], why)
                skipped.add(c["id"])
                continue
            keep.append(c)
            pool.add(c)
        return [s for s in srcs if s["id"] not in skipped]

    # ------------------------------------------------------------------ deleting (bot first, then the owning account)
    async def _pace_edit(self, chat: int) -> None:
        gap = float(features.cfg(KEY, "edit_gap", 1.2) or 1.2)
        wait = self._edit_last.get(chat, 0) + gap - time.monotonic()
        if wait > 0:
            await self.sleep(wait)
        self._edit_last[chat] = time.monotonic()

    async def delete(self, chat: int, ids: list[int]) -> set[int]:
        done: set[int] = set()
        ids = [int(i) for i in ids if i]
        tgu = getattr(self.hub, "tguser", None)
        for i in range(0, len(ids), 100):
            part = ids[i:i + 100]
            await self._pace_edit(chat)
            ok = False
            for _try in range(2):
                try:
                    await self.hub.tg.call("deleteMessages", chat_id=chat, message_ids=part)
                    ok = True
                    break
                except TGError as e:
                    if e.code == 429 and e.retry_after and e.retry_after <= 300:
                        await self.sleep(e.retry_after + 0.5)
                        continue
                    log.info("dedupe delete by the bot (%s): %s", chat, e)
                    break
            if ok:
                done |= set(part)
                continue
            if tgu is not None and tgu.configured():
                try:
                    c = await tgu.client()
                    ent = await tgu.peer(chat)
                    await c.delete_messages(ent, part, revoke=True)
                    done |= set(part)
                except Exception as e:  # noqa: BLE001 - kept; tried again next round
                    log.info("dedupe delete by the account (%s): %s", chat, e)
        return done

    # ------------------------------------------------------------------ the sweep
    def _mark(self, tkey: str) -> int:
        try:
            return int(self.db.meta_get(f"dd:sweep:{tkey}", str(START)) or START)
        except ValueError:
            return START

    def status(self, tkey: str) -> dict:
        total = self.db.one("SELECT COUNT(DISTINCT post) c FROM vp_files WHERE tkey=?", (tkey,))["c"]
        mark = self._mark(tkey)
        done = self.db.one("SELECT COUNT(DISTINCT post) c FROM vp_files WHERE tkey=? AND post<=?", (tkey, mark))["c"]
        if self.db.meta_get(f"dd:done:{tkey}", ""):
            done = total
        deleted = self.db.one("SELECT COUNT(*) c FROM dd_log WHERE tkey=?", (tkey,))["c"]
        twins = self.db.one("SELECT COUNT(*) c FROM vp_twins WHERE tkey=?", (tkey,))["c"]
        caps = int(self.db.meta_get(f"dd:caps:{tkey}", "0") or 0)
        return {"posts": total, "done": min(done, total), "deleted": deleted, "twins": twins, "captions": caps}

    async def sweep_round(self, t: dict, n_posts: int = ROUND_POSTS) -> dict:
        """The next posts of one target: twins deleted, captions without links. -> {posts, deleted, captions, end}."""
        tkey = t["key"]
        posts = self.hub.vault_posts
        mark = self._mark(tkey)
        pids = [int(r["post"]) for r in self.db.q("SELECT DISTINCT post FROM vp_files WHERE tkey=? AND post>? ORDER BY post LIMIT ?",
                                                    (tkey, mark, int(n_posts)))]
        res = {"posts": len(pids), "deleted": 0, "captions": 0, "end": not pids}
        thr = self.threshold()
        all_rows: list = []
        for pid in pids:
            if features.on(SAMPLE_KEY) and pid > 0:
                async with posts._lock_for(tkey, pid):
                    res["deleted"] += await self._drop_samples(t, pid)
            rows = self.db.q("SELECT * FROM vp_files WHERE tkey=? AND post=?", (tkey, pid))
            all_rows += rows
            if self.on() and len(rows) > 1:
                def twins(rows=rows):
                    metas = self.metas([r["source_id"] for r in rows])
                    return D.clusters([{**metas[int(r["source_id"])], "msg_id": r["msg_id"], "added": r["added"]} for r in rows
                                       if int(r["source_id"]) in metas], thr)
                groups = twins() if len(rows) <= 200 else await asyncio.to_thread(twins)      # 2.40.6
                if groups:
                    async with posts._lock_for(tkey, pid):
                        res["deleted"] += await self._drop(t, pid, groups, thr)
            self.db.meta_set(f"dd:sweep:{tkey}", str(pid))
        if self.captions_on() and all_rows:
            alive = [r for r in all_rows if self.db.one("SELECT 1 FROM vp_files WHERE tkey=? AND source_id=?", (tkey, r["source_id"]))]
            res["captions"] = await self.fix_captions(t, alive)
        if res["end"]:
            self.db.meta_set(f"dd:done:{tkey}", str(time.time()))
            self.db.meta_set(f"dd:sweep:{tkey}", str(START))
        return res

    async def _drop(self, t: dict, pid: int, groups: list[list[dict]], thr: float) -> int:
        tkey, chat = t["key"], t["chat_id"]
        plan = []                                                  # (dropped, keeper, why)
        alive = await self._alive(chat, [x["msg_id"] for g in groups for x in g])
        for g in groups:
            if alive is not None:                                  # the last copy is never deleted: only living keepers
                g = [x for x in g if int(x["msg_id"]) in alive]
                if len(g) < 2:
                    continue
            keeper = D.pick_keeper(g)
            for x in g:
                if x is keeper:
                    continue
                plan.append((x, keeper, D.same_file(x, keeper, thr) or "size_fuzzy"))
        if not plan:
            return 0
        gone = await self.delete(chat, [x["msg_id"] for x, _k, _w in plan])
        n = 0
        with self.db.batch():
            for x, keeper, why in plan:
                if int(x["msg_id"]) not in gone:
                    continue
                self.db.x("DELETE FROM vp_files WHERE tkey=? AND source_id=?", (tkey, x["id"]), mark_dirty=False)
                self.db.x("DELETE FROM vault_files WHERE chat_id=? AND msg_id=?", (chat, x["msg_id"]), mark_dirty=False)
                self.record_twin(tkey, x["id"], keeper["id"], why)
                self.db.x("INSERT INTO dd_log(tkey,chat_id,msg_id,source_id,kept_msg,name,size,reason,at) VALUES(?,?,?,?,?,?,?,?,?)",
                          (tkey, chat, x["msg_id"], x["id"], keeper["msg_id"], x["name"][:300], int(x["size"] or 0), why, time.time()),
                          mark_dirty=False)
                n += 1
        if n:
            await self._refresh_post(t, pid)
        return n

    async def _alive(self, chat: int, ids: list[int]) -> set[int] | None:
        """Which of these messages still exist in the target (the account reads them). None: can't tell (no account),
        then the records are trusted."""
        tgu = getattr(self.hub, "tguser", None)
        if tgu is None or not tgu.configured() or not ids:
            return None
        try:
            c = await tgu.client()
            ent = await tgu.peer(chat)
            out: set[int] = set()
            for i in range(0, len(ids), 100):
                for m in await c.get_messages(ent, ids=[int(x) for x in ids[i:i + 100]]) or []:
                    if m is not None and getattr(m, "media", None) is not None:
                        out.add(int(m.id))
            return out
        except Exception as e:  # noqa: BLE001
            log.info("dedupe alive check %s: %s", chat, e)
            return None

    async def _drop_samples(self, t: dict, pid: int) -> int:
        """Samples / trailers already in this target: deleted, but only while a full copy of the movie is here too."""
        tkey, chat = t["key"], t["chat_id"]
        rows = self.db.q("SELECT f.*, s.name, s.size, s.duration FROM vp_files f JOIN movie_sources s ON s.id=f.source_id "
                         "WHERE f.tkey=? AND f.post=?", (tkey, pid))
        if len(rows) < 2:
            return 0
        smp = self.samples_among({r["movie_id"] for r in rows})
        drop = [r for r in rows if r["source_id"] in smp]
        if not drop:
            return 0
        rt = {int(m["id"]): int(m["runtime"] or 0) * 60 for m in self.db.q(
            f"SELECT id, runtime FROM movies WHERE id IN ({','.join('?' * len({r['movie_id'] for r in drop}))})",
            tuple({r["movie_id"] for r in drop}))}
        keep = [r for r in rows if r["source_id"] not in smp and (r["duration"] or 0) >= rt.get(int(r["movie_id"]), 0) * FULL_MIN > 0]
        if not keep:                                    # the full copy is not in this target: nothing is deleted here
            return 0
        drop = [r for r in drop if any(k["movie_id"] == r["movie_id"] for k in keep)]
        if not drop:
            return 0
        gone = await self.delete(chat, [r["msg_id"] for r in drop])
        n = 0
        with self.db.batch():
            for r in drop:
                if int(r["msg_id"]) not in gone:
                    continue
                self.db.x("DELETE FROM vp_files WHERE tkey=? AND source_id=?", (tkey, r["source_id"]), mark_dirty=False)
                self.db.x("DELETE FROM vault_files WHERE chat_id=? AND msg_id=?", (chat, r["msg_id"]), mark_dirty=False)
                self.db.x("INSERT INTO dd_log(tkey,chat_id,msg_id,source_id,kept_msg,name,size,reason,at) VALUES(?,?,?,?,?,?,?,?,?)",
                          (tkey, chat, r["msg_id"], r["source_id"], keep[0]["msg_id"], (r["name"] or "")[:300], int(r["size"] or 0),
                           "sample", time.time()), mark_dirty=False)
                n += 1
        if n:
            await self._refresh_post(t, pid)
        return n

    async def _refresh_post(self, t: dict, pid: int) -> None:
        posts = self.hub.vault_posts
        if t.get("layout") == "stream":
            posts._toc_dirty(t["key"])
            return
        try:
            mem = posts.members(t, pid)
            if not mem:
                return
            coll = posts.collection_of(mem[0]["id"]) if pid < 0 else None
            row = self.db.one("SELECT thread FROM vp_posts WHERE tkey=? AND movie_id=?", (t["key"], pid))
            await posts._update_post(t, pid, mem, coll, int(row["thread"]) if row else 0)
        except Exception as e:  # noqa: BLE001
            log.info("dedupe post refresh %s/%s: %s", t["key"], pid, e)

    # ------------------------------------------------------------------ captions without links
    async def _bot_id(self) -> int:
        if not self._bot_uid:
            try:
                me = await self.hub.tg.call("getMe")
                self._bot_uid = int((me or {}).get("id") or 0)
            except Exception:  # noqa: BLE001
                self._bot_uid = 0
        return self._bot_uid

    async def _scan_id(self) -> int:
        if getattr(self, "_scan_uid", None) is None:
            self._scan_uid = 0
            g2 = getattr(self.hub, "g2", None)
            if g2 is not None and g2.scan_user.configured():
                try:
                    me = await (await g2.scan_user.client()).get_me()
                    self._scan_uid = int(getattr(me, "id", 0) or 0)
                except Exception:  # noqa: BLE001
                    self._scan_uid = 0
        return self._scan_uid

    async def fix_captions(self, t: dict, rows: list) -> int:
        """The captions of these files (vp_files rows of one target) without links. -> how many were edited."""
        chat, tkey = t["chat_id"], t["key"]
        ids = [int(r["msg_id"]) for r in rows if r["msg_id"]]
        if not ids:
            return 0
        tgu = getattr(self.hub, "tguser", None)
        fixed = 0
        if tgu is not None and tgu.configured():
            try:
                c = await tgu.client()
                ent = await tgu.peer(chat)
                me_bot = await self._bot_id()
                for i in range(0, len(ids), 100):
                    msgs = await c.get_messages(ent, ids=ids[i:i + 100])
                    for m in msgs or []:
                        if m is None or not getattr(m, "media", None):
                            continue
                        text = getattr(m, "message", "") or ""
                        ents = getattr(m, "entities", None) or []
                        if not has_links(text, ents):
                            continue
                        new = strip_links(text)
                        if await self._edit_caption(chat, m, new, me_bot, c, ent):
                            fixed += 1
            except Exception as e:  # noqa: BLE001 - the account can't read this target: the database is checked
                log.info("captions via the account (%s): %s", chat, e)
                fixed += await self._fix_from_db(t, rows)
        else:
            fixed += await self._fix_from_db(t, rows)
        if fixed:
            self.db.meta_set(f"dd:caps:{tkey}", str(int(self.db.meta_get(f"dd:caps:{tkey}", "0") or 0) + fixed))
        return fixed

    async def _edit_caption(self, chat: int, m, new: str, bot_id: int, c, ent) -> bool:
        sender = int(getattr(m, "sender_id", 0) or 0)
        if sender and sender == int(chat):                 # 2.50.0: an anonymous admin - the group shows as its sender
            return await self._edit_anonymous(chat, m, new, c, ent)
        scan_id = await self._scan_id()
        if scan_id and sender == scan_id:                  # forwarded by the scanning account (🚀): it edits it, later
            self.queue_caption(chat, int(m.id), new, by="scan")
            return True
        hb = getattr(self.hub, "helpers", None)
        helper = hb.client(sender) if hb is not None and sender and sender in hb.ids() else None
        await self._pace_edit(chat)
        try:
            if helper is not None:                     # 2.40.4: a file a helper bot copied - only it may edit it
                await helper.call("editMessageCaption", chat_id=chat, message_id=int(m.id), caption=new[:1024])
            elif bot_id and sender == bot_id:
                await self.hub.tg.call("editMessageCaption", chat_id=chat, message_id=int(m.id), caption=new[:1024])
            elif getattr(m, "out", False):
                await c.edit_message(ent, m.id, new[:1024], formatting_entities=[])
            else:
                return False                      # somebody else's message: never touched
            return True
        except TGError as e:
            if "not modified" in (e.description or ""):
                return False
            if e.code == 429 and e.retry_after:
                await self.sleep(min(300, e.retry_after) + 0.5)
            log.info("caption edit %s/%s: %s", chat, getattr(m, "id", 0), e)
        except Exception as e:  # noqa: BLE001
            log.info("caption edit by the account %s/%s: %s", chat, getattr(m, "id", 0), e)
        return False

    async def _edit_anonymous(self, chat: int, m, new: str, c, ent) -> bool:
        """Who sent an anonymous message is in vp_sender (noted when it was sent): that one edits it. Not noted: the
        personal account when it is its own, else the main bot and then each helper bot try."""
        an = getattr(self.hub, "anon", None)
        who = an.who(chat, int(m.id)) if an is not None else ""
        if who == "scan":
            self.queue_caption(chat, int(m.id), new, by="scan")
            return True
        if who == "me" or (not who and getattr(m, "out", False)):
            try:
                await c.edit_message(ent, m.id, new[:1024], formatting_entities=[])
                return True
            except Exception as e:  # noqa: BLE001
                log.info("anonymous caption by the account %s/%s: %s", chat, m.id, e)
                return False
        hb = getattr(self.hub, "helpers", None)
        bots: list = []
        if who.startswith("helper:") and hb is not None:
            bots.append(hb.client(int(who.split(":", 1)[1])))
        if who in ("", "bot"):
            bots.append(self.hub.tg)
        if not who and hb is not None:
            bots += [hb.client(i) for i in sorted(hb.ids())]
        for tg in [b for b in bots if b is not None]:
            await self._pace_edit(chat)
            try:
                await tg.call("editMessageCaption", chat_id=chat, message_id=int(m.id), caption=new[:1024])
                return True
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return False
                if e.code == 429 and e.retry_after:
                    await self.sleep(min(300, e.retry_after) + 0.5)
        return False

    async def _fix_from_db(self, t: dict, rows: list) -> int:
        """Without the account: the captions the bot wrote itself (file_caption) are known; only those are fixed."""
        posts = self.hub.vault_posts
        n = 0
        for r in rows:
            s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (r["source_id"],))
            m = self.db.one("SELECT * FROM movies WHERE id=?", (r["movie_id"],))
            if not s or not m:
                continue
            raw = posts.file_caption(dict(s), dict(m), clean=False)
            if not has_links(raw):
                continue
            await self._pace_edit(t["chat_id"])
            try:
                await self.hub.tg.call("editMessageCaption", chat_id=t["chat_id"], message_id=int(r["msg_id"]),
                                       caption=strip_links(raw)[:1024])
                n += 1
            except TGError as e:
                log.info("caption edit (db) %s: %s", r["msg_id"], e)
        return n

    def queue_caption(self, chat: int, msg_id: int, caption: str, by: str = "bot") -> None:
        self.db.x("INSERT OR REPLACE INTO vp_capfix(chat_id,msg_id,caption,tries,by_acct) VALUES(?,?,?,0,?)",
                  (int(chat), int(msg_id), caption[:1024], by), mark_dirty=False)

    async def _scan_edit(self, chat: int, msg_id: int, caption: str, acct: str = "scan") -> None:
        """A caption of a file an account forwarded (🚀; 2.46.0: "me" - the personal account): only it can edit it."""
        su = self.hub.g2.scan_user if acct == "scan" else self.hub.tguser
        c = await su.client()
        await self.sleep(float(features.cfg(KEY, "account_edit_gap", 2.5) or 2.5))
        await c.edit_message(await su.peer(chat), int(msg_id), caption, formatting_entities=[])

    async def run_capfix(self, limit: int = 200) -> int:
        """Captions that wait (files copied in a batch, or forwarded by the scanning account): written at the editing
        pace, by whoever sent the file."""
        n = 0
        for r in self.db.q("SELECT * FROM vp_capfix ORDER BY tries, chat_id, msg_id LIMIT ?", (int(limit),)):
            if r["by_acct"] in ("scan", "me"):
                try:
                    await self._scan_edit(int(r["chat_id"]), int(r["msg_id"]), r["caption"], r["by_acct"])
                    self.db.x("DELETE FROM vp_capfix WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                    n += 1
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    from .tguser.governor import flood_of
                    secs = flood_of(e)
                    if "not modified" in str(e).lower() or r["tries"] >= 4:
                        self.db.x("DELETE FROM vp_capfix WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                    else:
                        self.db.x("UPDATE vp_capfix SET tries=tries+1 WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]),
                                  mark_dirty=False)
                    if secs:
                        await self.sleep(min(600, secs) + 1)
                continue
            await self._pace_edit(int(r["chat_id"]))
            try:
                await self.hub.tg.call("editMessageCaption", chat_id=r["chat_id"], message_id=r["msg_id"], caption=r["caption"])
                self.db.x("DELETE FROM vp_capfix WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                n += 1
            except TGError as e:
                if "not modified" in (e.description or "") or "not found" in (e.description or "").lower() or r["tries"] >= 4:
                    self.db.x("DELETE FROM vp_capfix WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                    continue
                self.db.x("UPDATE vp_capfix SET tries=tries+1 WHERE chat_id=? AND msg_id=?", (r["chat_id"], r["msg_id"]), mark_dirty=False)
                if e.code == 429 and e.retry_after:
                    await self.sleep(min(300, e.retry_after) + 0.5)
        return n

    # ------------------------------------------------------------------ the runners (one per target, all at once)
    def report_text(self) -> str:
        posts = self.hub.vault_posts
        lines = ["🧹 ניקוי כפולים וקישורים במחסנים"]
        tot_del = 0
        for t in posts.targets():
            st = self.status(t["key"])
            tot_del += st["deleted"]
            pct = int(st["done"] * 100 / st["posts"]) if st["posts"] else 100
            lines.append(f"{self.target_name(t)}: {pct}% · נמחקו {st['deleted']:,} כפולים · {st['captions']:,} כיתובים בלי קישור")
        lines.append(f"\nבסך הכול נמחקו {tot_del:,} כפולים. מקבוצות המקור לא נמחק כלום.")
        return "\n".join(lines)

    def target_name(self, t: dict) -> str:
        k = t["key"]
        if k == "v":
            return "📦 המחסן"
        if k == "o":
            return "🔒 הקבוצה הפרטית"
        if k == "a":
            return "📼 המחסן שלי"
        if k == "c":
            return "📢 ערוץ המחסן"
        row = self.db.one("SELECT title FROM genre_mirrors WHERE chat_id=?", (t["chat_id"],))
        return "🎭 " + ((row["title"] if row else "") or str(t["chat_id"]))

    async def run_target(self, t: dict) -> dict:
        tot = {"posts": 0, "deleted": 0, "captions": 0}
        while True:
            try:
                r = await self.sweep_round(t)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - this target waits for the next loop
                log.warning("dedupe %s: %s", t["key"], e)
                break
            for k in tot:
                tot[k] += r[k]
            if r["deleted"] or r["captions"]:
                await self._news()
            if r["end"]:
                break
            await self.sleep(0.5)
        return tot

    async def _news(self) -> None:
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            try:
                await v.news(self.report_text(), key="dedupe",
                             markup={"inline_keyboard": [[{"text": "📋 מה נמחק", "callback_data": "dd:log"}]]})
            except Exception:  # noqa: BLE001
                pass

    def due(self, tkey: str) -> bool:
        try:
            last = float(self.db.meta_get(f"dd:done:{tkey}", "0") or 0)
        except ValueError:
            last = 0
        return time.time() - last > 24 * 3600

    def start(self) -> int:
        """A sweep runner for every target that is due and not running. -> how many started."""
        if not (self.on() or self.captions_on()):
            return 0
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not features.on("vault_posts"):
            return 0
        n = 0
        for t in posts.targets():
            k = t["key"]
            task = self._runners.get(k)
            if task is not None and not task.done():
                continue
            if not self.due(k):
                continue
            self._runners[k] = asyncio.get_running_loop().create_task(self.run_target(t))
            n += 1
        if self._cap_task is None or self._cap_task.done():
            if self.db.one("SELECT 1 FROM vp_capfix LIMIT 1"):
                self._cap_task = asyncio.get_running_loop().create_task(self.run_capfix())
        return n

    def running(self) -> list[str]:
        return [k for k, task in self._runners.items() if not task.done()]

    async def loop(self) -> None:
        await self.sleep(120)
        while True:
            try:
                self.start()
            except Exception as e:  # noqa: BLE001
                log.warning("dedupe loop: %s", e)
            await self.sleep(300)

    # ------------------------------------------------------------------ the screen (/dedupe and 🧹 in the storage banner)
    def screen(self) -> tuple[str, dict]:
        text = self.report_text()
        run = self.running()
        if run:
            text += "\n\n▶️ רץ עכשיו: " + ", ".join(self.target_name(t) for t in self.hub.vault_posts.targets() if t["key"] in run)
        rows = [[{"text": "📋 מה נמחק", "callback_data": "dd:log"}, {"text": "▶️ להריץ עכשיו", "callback_data": "dd:run"}]]
        return text, {"inline_keyboard": rows}

    def log_text(self, limit: int = 30) -> str:
        from .vault_posts import link
        rows = self.db.q("SELECT * FROM dd_log ORDER BY id DESC LIMIT ?", (int(limit),))
        if not rows:
            return "📋 עוד לא נמחקו כפולים."
        lines = [f"📋 {len(rows)} הכפולים האחרונים שנמחקו:"]
        for r in rows:
            thr = self.db.one("SELECT thread FROM vp_files f JOIN vp_posts p ON p.tkey=f.tkey AND p.movie_id=f.post "
                              "WHERE f.tkey=? AND f.msg_id=?", (r["tkey"], r["kept_msg"]))
            kept = link(r["chat_id"], int(thr["thread"]) if thr else 0, r["kept_msg"]) if r["kept_msg"] else ""
            lines.append(f"🗑 {esc(r['name'][:70])} ({hsize(r['size'])}) · {REASON_HE.get(r['reason'], r['reason'])}"
                         + (f' → <a href="{kept}">נשאר</a>' if kept else ""))
        return "\n".join(lines)[:4000]

    async def show(self, chat: int, edit: int | None = None) -> None:
        text, kb = self.screen()
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup=kb)
                return
            except TGError:
                pass
        await self.hub.tg.send_message(chat, text, reply_markup=kb)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט יכולים ללחוץ כאן.")
            return
        act = data.split(":")[1] if ":" in data else ""
        private = chat == uid
        if act == "show":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, **({} if private else {"text": "שלחתי לך את המסך בפרטי"}))
            await self.show(uid)
            return
        if act == "log":                                    # from 📣: the list goes to the admin in private
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, **({} if private else {"text": "שלחתי לך את הרשימה בפרטי"}))
            await tg.send_message(uid, self.log_text(), parse_mode="HTML", disable_web_page_preview=True)
            return
        if act == "run":
            for k in list(self._runners):
                self.db.meta_set(f"dd:done:{k}", "0")
            for t in self.hub.vault_posts.targets():
                self.db.meta_set(f"dd:done:{t['key']}", "0")
            n = self.start()
            await tg.call("answerCallbackQuery", callback_query_id=cb_id,
                          text=f"▶️ הניקוי רץ ב-{n} מחסנים במקביל" if n else "הניקוי כבר רץ")
            await self.show(chat, edit=msg_id)
            return
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
        await self.show(chat, edit=msg_id)
