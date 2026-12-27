"""2.40.3: after the update everything is rebuilt in the new layout (app/vp_layout.py), by itself, in the background.

Once: episodes that were read as movies ("ע3 פ41") go back to their series (catalog.reparse_episodes).
Then, for every storage target (each its own runner, at the same time as the sending runners, the same per-group pace):
  1. posts of titles that have nothing to show any more (an "episode movie"): their files are copied into their series
     first (from the group itself - no account needed), then the old post goes. A file that belongs nowhere is kept.
  2. old copies of moved files are deleted (only when another copy of the file is in place).
  3. posts made before 2.40.3 (files as replies, a table of contents as a reply, season stickers): the title is sent
     again - a post per season, the files in order, the table of contents inside the post - and the old messages go.
     Oldest first, so the topic keeps its order. Goes on after a restart (each rebuilt post is marked).
  4. flat posts that a later file came into: sent again in one block.
Progress in 📣 (edited in place). Nothing in the groups the files came from is touched.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("vault.relayout")

KEY = "posts_flat"
PER_ROUND = 5
RECAP = "recap:"                # + target key -> {"want": "on"|"off", "pos": last post id done, "done": bool}
RECAP_ROUND = 10


class Relayout:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._runners: dict[str, asyncio.Task] = {}
        self._failed: dict[tuple, int] = {}
        self.sleep = asyncio.sleep

    def posts(self):
        return getattr(self.hub, "vault_posts", None)

    @staticmethod
    def on() -> bool:
        return features.on(KEY) and features.on("vault_posts")

    # ------------------------------------------------------------------ what is left
    def left(self, tkey: str) -> int:
        return self.db.one("SELECT COUNT(*) c FROM vp_posts WHERE tkey=? AND layout<2", (tkey,))["c"]

    def done(self, tkey: str) -> int:
        return self.db.one("SELECT COUNT(*) c FROM vp_posts WHERE tkey=? AND layout>=2", (tkey,))["c"]

    def report_text(self) -> str:
        posts = self.posts()
        dd = getattr(self.hub, "dedupe", None)
        lines = ["🧱 סידור מחדש של המחסנים: פוסט לכל עונה, הקבצים לפי הסדר בלי תיוג, "
                 + ("תוכן העניינים בתוך הפוסט" if features.on("posts_toc") else "בפוסט כמה קבצים ופרקים")]
        total_left = 0
        for t in posts.targets():
            if t.get("layout") == "stream":
                continue
            left, done = self.left(t["key"]), self.done(t["key"])
            total_left += left
            name = dd.target_name(t) if dd is not None else t["key"]
            pct = int(done * 100 / max(1, done + left))
            lines.append(f"{name}: {pct}% · נשארו {left:,} פוסטים")
        moved = self.db.meta_get("relayout:moved", "")
        if moved:
            lines.append(f"\n🔁 {moved}")
        lines.append("\n✅ הכול סודר." if not total_left else "\nממשיך ברקע, גם אחרי עדכון. מקבוצות המקור לא נוגעים בכלום.")
        return "\n".join(lines)

    async def _news(self) -> None:
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            try:
                await v.news(self.report_text(), key="relayout")
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 2.42.1: the captions again when posts_toc changes
    def _recap(self, tkey: str) -> dict:
        import json
        want = "on" if features.on("posts_toc") else "off"
        try:
            st = json.loads(self.db.meta_get(RECAP + tkey, "") or "{}")
        except ValueError:
            st = {}
        if st.get("want") != want:
            st = {"want": want, "pos": 0, "done": False}
        return st

    def recap_due(self, tkey: str) -> bool:
        st = self._recap(tkey)
        if st.get("done"):
            return False
        return bool(self.db.one("SELECT 1 FROM vp_posts WHERE tkey=? AND layout>=2 AND post_id>? LIMIT 1", (tkey, int(st["pos"]))))

    async def recaption(self, t: dict, limit: int = RECAP_ROUND) -> int:
        """The next flat posts get their caption again: with the table of contents (switch on) or with the counts (off)."""
        import json
        tkey = t["key"]
        st = self._recap(tkey)
        if st.get("done"):
            return 0
        dd = getattr(self.hub, "dedupe", None)
        rows = self.db.q("SELECT movie_id, post_id FROM vp_posts WHERE tkey=? AND layout>=2 AND post_id>? ORDER BY post_id LIMIT ?",
                         (tkey, int(st["pos"]), int(limit)))
        n = 0
        for r in rows:
            if dd is not None:
                await dd._refresh_post(t, int(r["movie_id"]))
                n += 1
            st["pos"] = int(r["post_id"])
        if len(rows) < limit:                                     # the end: posts made from now on are made right
            st["done"] = True
        self.db.meta_set(RECAP + tkey, json.dumps(st))
        return n

    # ------------------------------------------------------------------ one target
    async def fix_orphans(self, t: dict, limit: int = 50) -> int:
        posts = self.posts()
        n = 0
        for pid in await asyncio.to_thread(posts.orphans, t["key"], limit):
            for owner in posts.owners_of_orphan(t["key"], pid):           # the files go to their real title first
                try:
                    await posts.place_title(t["key"], owner, bridge=False)
                except Exception as e:  # noqa: BLE001
                    log.info("orphan owner %s: %s", owner, e)
            try:
                await posts.drop_orphan(t, pid)
                n += 1
            except Exception as e:  # noqa: BLE001
                log.info("orphan %s: %s", pid, e)
        return n

    def _next_old(self, tkey: str, limit: int) -> list[int]:
        skip = [pid for (k, pid), c in self._failed.items() if k == tkey and c >= 3]
        q = ("SELECT movie_id FROM vp_posts WHERE tkey=? AND layout<2 AND NOT (layout=1 AND EXISTS "   # 2.51.0: built already
             "(SELECT 1 FROM vp_done d WHERE d.tkey=vp_posts.tkey AND d.movie_id=vp_posts.movie_id))")
        if skip:
            q += f" AND movie_id NOT IN ({','.join('?' * len(skip))})"
        return [int(r["movie_id"]) for r in self.db.q(q + " ORDER BY post_id LIMIT ?", (tkey, *skip, int(limit)))]

    async def rebuild(self, t: dict, pid: int) -> bool:
        posts = self.posts()
        if posts._lock_for(t["key"], pid).locked():
            return False
        if posts.huge(pid):                                        # 2.40.6: not a real title - left as it is
            self._failed[(t["key"], pid)] = 3
            return False
        try:
            await posts.reorder(t["key"], pid)
            if hasattr(posts, "mark_done"):
                posts.mark_done(t["key"], pid)                      # 2.51.0: nobody rebuilds it again
            return True
        except Exception as e:  # noqa: BLE001 - tried again later (3 times at most in this run)
            k = (t["key"], pid)
            self._failed[k] = self._failed.get(k, 0) + 1
            log.info("relayout %s/%s: %s", t["key"], pid, e)
            return False

    async def run_target(self, t: dict) -> int:
        posts = self.posts()
        tkey = t["key"]
        n = 0
        await self.fix_orphans(t)
        await posts.empty_trash(t["chat_id"])
        last_news = 0.0
        while self.on() and not self._paused():
            ids = self._next_old(tkey, PER_ROUND)
            if not ids:
                break
            for pid in ids:
                if await self.rebuild(t, pid):
                    n += 1
            await self.fix_orphans(t, 10)
            await posts.empty_trash(t["chat_id"])
            if time.monotonic() - last_news > 30:
                await self._news()
                last_news = time.monotonic()
            await self.sleep(0.2)
        while self.on() and self.recap_due(tkey):                 # 2.42.1: counts instead of the table of contents
            n += await self.recaption(t)
            await posts.empty_trash(t["chat_id"])
            await self.sleep(0.2)
        sx = getattr(self.hub, "seasons", None)
        for r in self.db.q("SELECT movie_id FROM vp_resort WHERE tkey=? ORDER BY at LIMIT 20", (tkey,)):
            self.db.x("DELETE FROM vp_resort WHERE tkey=? AND movie_id=?", (tkey, r["movie_id"]), mark_dirty=False)
            if sx is not None and sx.airing(int(r["movie_id"])):
                continue                                   # 2.43.0: on the air - sorted once, when the season ends
            if posts.scattered(tkey, r["movie_id"]) and await self.rebuild(t, r["movie_id"]):
                n += 1
        if n:
            await self._news()
        return n

    # ------------------------------------------------------------------ all of them
    async def reparse_once(self) -> dict:
        movies = getattr(self.hub, "movies", None)
        if movies is None or not hasattr(movies, "reparse_episodes"):
            return {}
        r = await asyncio.to_thread(movies.reparse_episodes)
        if r.get("moved"):
            self.db.meta_set("relayout:moved", f"{r['moved']:,} פרקים שנקלטו כסרטים חזרו ל-{r['series']:,} סדרות")
            await self._news()
        return r

    def _paused(self) -> bool:
        vc = getattr(self.hub, "vault_copy", None)
        return vc is not None and vc.paused()

    def start(self) -> int:
        posts = self.posts()
        if posts is None or not self.on() or self._paused():               # 2.49.0: ⏸ stops the rebuild too
            return 0
        n = 0
        for t in posts.targets():
            if t.get("layout") == "stream":
                continue
            task = self._runners.get(t["key"])
            if task is not None and not task.done():
                continue
            if not (self.left(t["key"]) or posts.orphans(t["key"], 1) or self.recap_due(t["key"])
                    or self.db.one("SELECT 1 FROM vp_resort WHERE tkey=? LIMIT 1", (t["key"],))
                    or self.db.one("SELECT 1 FROM vp_trash WHERE chat_id=? LIMIT 1", (t["chat_id"],))):
                continue
            self._runners[t["key"]] = asyncio.get_running_loop().create_task(self.run_target(t))
            n += 1
        return n

    async def loop(self) -> None:
        await self.sleep(60)
        try:
            await self.reparse_once()
        except Exception as e:  # noqa: BLE001
            log.warning("reparse episodes: %s", e)
        while True:
            try:
                self.start()
            except Exception as e:  # noqa: BLE001
                log.warning("relayout loop: %s", e)
            await self.sleep(120)
