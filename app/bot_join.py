"""2.44.0 bot_join_groups: the bot joins the source groups, so it copies their files to the storage itself.

A bot copies a message only from a chat it is in. The source groups are other people's, so until now every file went
through an account (the personal account sends it to the bot, or the scan account forwards it). When the bot is in the
group, it copies the file straight into the storage, with its own caption, in one request, and no account is touched.

* Joining: the SCAN account (never the personal one) adds the bot to a group where it is allowed to add members (an
  admin with that right, or a group that lets its members add people). Never a channel (a bot can be only an admin
  there). Groups with the most files still waiting first, one every 10 minutes, at most 15 a day. A refusal is not
  tried again for 30 days; PEER_FLOOD / a restriction stops the joining for 3 days (and 📣 is told once).
* Membership is checked with the Bot API (getChatMember) and kept: a group the bot was removed from is found when a
  copy fails, and then the files go the old way (scan account / bridge) again.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features
from .telegram import TGError

log = logging.getLogger("hub.botjoin")

KEY = "bot_join_groups"
SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_groups(
  chat_id INTEGER PRIMARY KEY, member INTEGER NOT NULL DEFAULT 0, checked REAL NOT NULL DEFAULT 0,
  tried REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);
"""
EVERY = 600
PER_DAY = 15
RETRY_DAYS = 30
STOP_DAYS = 3
CHECK_TTL = 6 * 3600


class BotJoin:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._member: dict[int, bool] = {}
        self._loaded = False
        self._bot: dict | None = None

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ is the bot there
    def _load(self) -> None:
        if not self._loaded:
            self._member = {int(r["chat_id"]): bool(r["member"]) for r in self.db.q("SELECT chat_id, member FROM bot_groups")}
            self._loaded = True

    def member(self, chat: int) -> bool:
        """What is known (no request): the bot copies from this group itself."""
        self._load()
        return self._member.get(int(chat), False)

    def _set(self, chat: int, member: bool, error: str = "", tried: bool = False) -> None:
        now = time.time()
        self.db.x("INSERT INTO bot_groups(chat_id,member,checked,tried,error) VALUES(?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                  "member=excluded.member, checked=excluded.checked, error=excluded.error"
                  + (", tried=excluded.tried" if tried else ""), (int(chat), 1 if member else 0, now, now if tried else 0, error[:200]),
                  mark_dirty=False)
        self._load()
        self._member[int(chat)] = member

    def gone(self, chat: int) -> None:
        """A copy from the group failed: the bot is not there (any more)."""
        self._set(chat, False, "copy failed")

    async def bot(self) -> dict:
        if self._bot is None:
            self._bot = await self.hub.tg.call("getMe") or {}
        return self._bot

    async def check(self, chat: int) -> bool:
        """Ask Telegram (getChatMember) and keep the answer."""
        try:
            me = await self.bot()
            m = await self.hub.tg.call("getChatMember", chat_id=int(chat), user_id=int(me.get("id") or 0))
            ok = isinstance(m, dict) and m.get("status") in ("member", "administrator", "creator", "restricted") \
                and m.get("is_member", True) is not False
        except TGError:
            ok = False
        self._set(chat, ok)
        return ok

    # ------------------------------------------------------------------ which groups
    def waiting_groups(self, limit: int = 30) -> list[int]:
        """Source groups whose files still wait for the storage, the most waiting first."""
        rows = self.db.q(
            "SELECT s.chat_id, COUNT(*) n FROM movie_sources s WHERE s.src='grp' AND s.chat_id<0 AND NOT EXISTS "
            "(SELECT 1 FROM vp_files f WHERE f.tkey='v' AND f.source_id=s.id) GROUP BY s.chat_id ORDER BY n DESC LIMIT ?",
            (int(limit) * 3,))
        out = []
        now = time.time()
        for r in rows:
            g = self.db.one("SELECT member, tried, checked FROM bot_groups WHERE chat_id=?", (r["chat_id"],))
            if g and g["member"]:
                continue
            if g and g["tried"] and now - float(g["tried"]) < RETRY_DAYS * 86400:
                continue
            out.append(int(r["chat_id"]))
            if len(out) >= limit:
                break
        return out

    def _today(self) -> int:
        k = f"botjoin:day:{features.today()}"
        return int(self.db.meta_get(k, "0") or 0)

    def _count(self) -> None:
        k = f"botjoin:day:{features.today()}"
        self.db.meta_set(k, str(self._today() + 1))

    def stopped(self) -> bool:
        return float(self.db.meta_get("botjoin:stop", "0") or 0) > time.time()

    # ------------------------------------------------------------------ joining
    @staticmethod
    def _invite_request(channel, user):
        from telethon.tl.functions.channels import InviteToChannelRequest
        return InviteToChannelRequest(channel=channel, users=[user])

    async def may_add(self, c, ent) -> bool:
        """The scan account may add members here (and it is a group, not a channel)."""
        if not getattr(ent, "megagroup", False) and type(ent).__name__ == "Channel":
            return False                                      # a channel: a bot only as an admin
        try:
            perms = await c.get_permissions(ent, "me")
        except Exception:  # noqa: BLE001
            return False
        if getattr(perms, "is_banned", False) or getattr(perms, "has_left", False):
            return False
        if getattr(perms, "is_admin", False):
            return bool(getattr(perms, "invite_users", False))
        rights = getattr(ent, "default_banned_rights", None)
        return not (rights is not None and getattr(rights, "invite_users", False))

    async def join(self, chat: int) -> str:
        """-> "member" | "joined" | "refused" | "stop" | "flood" | "skip"."""
        if await self.check(chat):
            return "member"
        g2 = getattr(self.hub, "g2", None)
        su = getattr(g2, "scan_user", None) if g2 is not None else None
        if su is None or not su.configured():
            return "skip"
        try:
            c = await su.client()
            ent = await su.peer(chat)
            if not await self.may_add(c, ent):
                self._set(chat, False, "no right to add", tried=True)
                return "refused"
            me = await self.bot()
            user = await c.get_input_entity(me.get("username") or int(me.get("id") or 0))
            await c(self._invite_request(ent, user))
        except Exception as e:  # noqa: BLE001
            from .speed import is_restricted
            from .tguser.governor import flood_of
            if flood_of(e) is not None:
                return "flood"
            if is_restricted(e):
                self.db.meta_set("botjoin:stop", str(time.time() + STOP_DAYS * 86400))
                await self._tell("🤖 טלגרם הגבילה את חשבון הסריקה, אז הוספת הבוט לקבוצות נעצרה ל-3 ימים.")
                return "stop"
            self._set(chat, False, f"{type(e).__name__}: {e}", tried=True)
            return "refused"
        self._count()
        ok = await self.check(chat)
        self._set(chat, ok, "" if ok else "added, not seen", tried=True)
        return "joined" if ok else "refused"

    async def _tell(self, text: str) -> None:
        say = getattr(getattr(self.hub, "perf", None), "_say", None)
        if say and self.db.meta_get("botjoin:told", "") != features.today():
            self.db.meta_set("botjoin:told", features.today())
            try:
                await say(text)
            except Exception:  # noqa: BLE001
                pass

    async def round(self) -> dict:
        out = {"joined": 0, "member": 0, "refused": 0}
        if not self.on() or self.stopped() or self._today() >= PER_DAY:
            return out
        for chat in await asyncio.to_thread(self.waiting_groups, 5):
            r = await self.join(chat)
            if r in out:
                out[r] += 1
            if r in ("joined", "stop", "flood"):
                break                                         # one at a time
        return out

    async def recheck(self, limit: int = 20) -> int:
        """Groups the bot is known to be in, checked again every 6 hours (it may have been removed)."""
        rows = self.db.q("SELECT chat_id FROM bot_groups WHERE member=1 AND checked<? LIMIT ?", (time.time() - CHECK_TTL, int(limit)))
        for r in rows:
            await self.check(int(r["chat_id"]))
        return len(rows)

    async def loop(self) -> None:
        await asyncio.sleep(240)
        while True:
            try:
                if self.on():
                    await self.recheck()
                    await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("bot join: %s", e)
            await asyncio.sleep(EVERY)

    def counts(self) -> dict:
        r = self.db.one("SELECT SUM(member) m, SUM(CASE WHEN member=0 AND tried>0 THEN 1 ELSE 0 END) no FROM bot_groups")
        return {"member": int(r["m"] or 0), "refused": int(r["no"] or 0), "today": self._today()}
