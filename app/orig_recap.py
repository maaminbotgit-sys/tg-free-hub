"""2.49.0 orig_captions: the files already in the storage get the group's own caption too (links and @usernames out,
hidden links as plain words).

* Every storage target (the main storage, the private group, the genre groups...), post by post, where it stopped
  last time. Each file gets file_caption() - the original caption, or the uniform one when the group's message had no
  caption - and only when it differs from what is there now.
* Only the one who sent a message can edit it: the bot edits its own (and a helper bot its own), the personal account
  the ones it forwarded, the scan account's are queued for it (vp_capfix, like a 🚀 forward). The current caption
  and the sender are read through the personal account; without it the bot tries its own edits only.
* Slowly: the bot at its editing pace, an account 2.5 seconds between edits; ⏸ (stop sending to the storage) stops this
  too, and so does a rebuild of the whole storage (🧱 in /crew: every file is sent again with its caption anyway). The
  progress is in 📣 ("✏️ כיתובים מקוריים").
"""
from __future__ import annotations

import asyncio
import logging

from . import features

log = logging.getLogger("hub.origrecap")

KEY = "orig_captions"
ROUND_POSTS = 20
EVERY = 30


class OrigRecap:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    def _mark(self, tkey: str) -> int:
        try:
            return int(self.db.meta_get(f"origcap:{tkey}", "0") or 0)
        except ValueError:
            return 0

    def done(self, tkey: str) -> bool:
        return self.db.meta_get(f"origcap:done:{tkey}", "") == "1"

    def status(self) -> dict:
        posts = getattr(self.hub, "vault_posts", None)
        out = {"posts": 0, "done": 0, "fixed": int(self.db.meta_get("origcap:fixed", "0") or 0)}
        for t in (posts.targets() if posts is not None else []):
            total = self.db.one("SELECT COUNT(DISTINCT post) c FROM vp_files WHERE tkey=?", (t["key"],))["c"]
            got = total if self.done(t["key"]) else self.db.one(
                "SELECT COUNT(DISTINCT post) c FROM vp_files WHERE tkey=? AND post<=?", (t["key"], self._mark(t["key"])))["c"]
            out["posts"] += total
            out["done"] += min(got, total)
        return out

    def line(self) -> str:
        if not self.on():
            return ""
        st = self.status()
        if not st["posts"] or st["done"] >= st["posts"]:
            return ""
        pct = int(st["done"] * 100 / st["posts"])
        return f"✏️ כיתובים מקוריים לקבצים שכבר במחסן: {pct}% ({st['done']:,} מתוך {st['posts']:,} פוסטים, {st['fixed']:,} תוקנו)"

    async def round(self, t: dict, n_posts: int = ROUND_POSTS) -> dict:
        """The next posts of one target. -> {"posts", "fixed", "end"}"""
        tkey = t["key"]
        mark = self._mark(tkey)
        pids = [int(r["post"]) for r in self.db.q(
            "SELECT DISTINCT post FROM vp_files WHERE tkey=? AND post>? AND post NOT IN (SELECT movie_id FROM vp_done WHERE tkey=?) "
            "ORDER BY post LIMIT ?", (tkey, mark, tkey, int(n_posts)))]       # 2.51.0: a rebuilt post has its captions already
        if not pids:
            self.db.meta_set(f"origcap:done:{tkey}", "1")
            return {"posts": 0, "fixed": 0, "end": True}
        rows = self.db.q(f"SELECT * FROM vp_files WHERE tkey=? AND post IN ({','.join('?' * len(pids))}) ORDER BY post, msg_id",
                         (tkey, *pids))
        want = {}
        posts = self.hub.vault_posts
        for r in rows:
            s = self.db.one("SELECT * FROM movie_sources WHERE id=?", (r["source_id"],))
            m = self.db.one("SELECT * FROM movies WHERE id=?", (r["movie_id"],))
            if s and m and r["msg_id"]:
                want[int(r["msg_id"])] = posts.file_caption(dict(s), dict(m))
        fixed = await self._apply(t, want) if want else 0
        self.db.meta_set(f"origcap:{tkey}", str(max(pids)))
        if fixed:
            self.db.meta_set("origcap:fixed", str(int(self.db.meta_get("origcap:fixed", "0") or 0) + fixed))
        return {"posts": len(pids), "fixed": fixed, "end": False}

    async def _apply(self, t: dict, want: dict[int, str]) -> int:
        chat = t["chat_id"]
        dd = self.hub.dedupe
        tgu = getattr(self.hub, "tguser", None)
        fixed = 0
        if tgu is not None and tgu.configured():
            try:
                c = await tgu.client()
                ent = await tgu.peer(chat)
                bot_id = await dd._bot_id()
                ids = sorted(want)
                for i in range(0, len(ids), 100):
                    for m in await c.get_messages(ent, ids=ids[i:i + 100]) or []:
                        if m is None or not getattr(m, "media", None):
                            continue
                        new = want.get(int(m.id), "")
                        if not new or (getattr(m, "message", "") or "") == new and not getattr(m, "entities", None):
                            continue                         # already so (and no hidden link left)
                        by_me = bool(getattr(m, "out", False))
                        if await dd._edit_caption(chat, m, new, bot_id, c, ent):
                            fixed += 1
                            if by_me:
                                await self.sleep(float(features.cfg(KEY, "account_gap", 2.5) or 2.5))
                return fixed
            except Exception as e:  # noqa: BLE001 - the account can't read this target: the bot's own only
                log.info("original captions via the account (%s): %s", chat, e)
        from .telegram import TGError
        for mid, new in want.items():
            if not new:
                continue
            await dd._pace_edit(chat)
            try:
                await self.hub.tg.call("editMessageCaption", chat_id=chat, message_id=mid, caption=new[:1024])
                fixed += 1
            except TGError as e:
                if e.code == 429 and getattr(e, "retry_after", 0):
                    await self.sleep(min(300, e.retry_after) + 0.5)
        return fixed

    async def loop(self) -> None:
        await asyncio.sleep(240)
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("original captions: %s", e)
            await asyncio.sleep(EVERY)

    async def step(self) -> int:
        vc = getattr(self.hub, "vault_copy", None)
        if not self.on() or (vc is not None and vc.paused()):
            return 0
        crew = getattr(self.hub, "crew", None)
        if crew is not None and self.db.meta_get("crew:rebuild", "") and crew.left()[0] > 0:
            return 0                                          # the rebuild sends every file again with its caption anyway
        posts = getattr(self.hub, "vault_posts", None)
        n = 0
        for t in (posts.targets() if posts is not None else []):
            if self.done(t["key"]):
                continue
            r = await self.round(t)
            n += r["fixed"]
            if not r["end"]:
                break                                         # one target at a time
        return n
