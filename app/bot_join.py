"""2.44.0 bot_join_groups: the bot joins the source groups (2.45.0: and channels), so it copies their files itself.

A bot copies a message only from a chat it is in. The source groups are other people's, so until now every file went
through an account (the personal account sends it to the bot, or the scan account forwards it). When the bot is in the
group, it copies the file straight into the storage, with its own caption, in one request, and no account is touched.

* Joining: the SCAN account (never the personal one) adds the bot to a group where it is allowed to add members (an
  admin with that right, or a group that lets its members add people). 2.45.0: a channel too, but Telegram lets a bot
  into a channel only as an admin, so only where the scan account may add admins (the owner, or an admin with that
  right); the bot then gets the smallest admin right there is ("other": no posting, no deleting, no members). Groups
  and channels with the most files still waiting first, one every 10 minutes, at most 15 a day. A refusal is not
  tried again for 30 days; PEER_FLOOD / a restriction stops the joining for 3 days (and 📣 is told once). A source the
  scan account is not in yet is not a refusal: it is tried again the next day (2.45.0 scan_follow puts it there).
* 2.45.0: the bot added by hand (my_chat_member) to a source group or channel is seen at once.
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
NOT_IN = "scan account not in"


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
        """A copy from the group failed: the bot is not there (any more). Checked again within 10 minutes (2.45.0: one
        failed copy no longer keeps the group out for 30 days)."""
        self._set(chat, False, "copy failed")

    def on_my_chat_member(self, upd: dict) -> bool:
        """2.45.0: the bot was added to (or removed from) a chat. A source group or channel is kept at once, so its files
        are copied by the bot from the next round. -> True when it was a source (the other handlers still run)."""
        chat = int(((upd or {}).get("chat") or {}).get("id") or 0)
        if not chat or not self.db.one("SELECT 1 FROM movie_sources WHERE chat_id=? AND src='grp' LIMIT 1", (chat,)):
            return False
        st = ((upd.get("new_chat_member") or {}).get("status") or "")
        self._set(chat, st in ("member", "administrator", "creator", "restricted"), "" if st else "no status")
        return True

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
            g = self.db.one("SELECT member, tried, checked, error FROM bot_groups WHERE chat_id=?", (r["chat_id"],))
            if g and g["member"]:
                continue
            if g and g["error"] == NOT_IN and now - float(g["checked"]) < 86400:
                continue                                      # the scan account is not there yet: tomorrow again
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

    @staticmethod
    def _admin_request(channel, user):
        """2.45.0: into a channel a bot comes only as an admin - with the smallest right there is ("other": it may stay an
        admin, and read; it may not post, edit, delete, add or remove anyone)."""
        from telethon.tl.functions.channels import EditAdminRequest
        from telethon.tl.types import ChatAdminRights
        return EditAdminRequest(channel=channel, user_id=user, admin_rights=ChatAdminRights(other=True), rank="")

    @staticmethod
    def is_channel(ent) -> bool:
        if getattr(ent, "broadcast", False):
            return True
        return type(ent).__name__ == "Channel" and not getattr(ent, "megagroup", False)

    async def may_add(self, c, ent) -> str:
        """How the scan account may bring the bot in here: "invite" (a group where it may add members), "admin" (2.45.0:
        a channel, or a group, where it may add admins), or "" (it may not)."""
        try:
            perms = await c.get_permissions(ent, "me")
        except Exception:  # noqa: BLE001
            return ""
        if getattr(perms, "is_banned", False) or getattr(perms, "has_left", False):
            return ""
        boss = bool(getattr(perms, "is_creator", False)) or (getattr(perms, "is_admin", False) and bool(getattr(perms, "add_admins", False)))
        if self.is_channel(ent):
            return "admin" if boss else ""                    # a channel: a bot only as an admin
        if getattr(perms, "is_admin", False):
            if getattr(perms, "invite_users", False):
                return "invite"
            return "admin" if boss else ""
        rights = getattr(ent, "default_banned_rights", None)
        return "" if (rights is not None and getattr(rights, "invite_users", False)) else "invite"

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
            inp = await su.peer(chat)
        except Exception:  # noqa: BLE001 - the scan account is not in this group / channel (yet)
            self._set(chat, False, NOT_IN)
            return "notin"
        try:
            try:
                ent = await c.get_entity(inp)                 # the whole chat (channel or group, its rules), not only its id
            except Exception:  # noqa: BLE001
                ent = inp
            mode = await self.may_add(c, ent)
            if not mode:
                self._set(chat, False, "no right to add", tried=True)
                return "refused"
            me = await self.bot()
            user = await c.get_input_entity(me.get("username") or int(me.get("id") or 0))
            await c(self._invite_request(inp, user) if mode == "invite" else self._admin_request(inp, user))
        except Exception as e:  # noqa: BLE001
            from .speed import is_restricted
            from .tguser.governor import flood_of
            if flood_of(e) is not None:
                return "flood"
            if is_restricted(e):
                self.db.meta_set("botjoin:stop", str(time.time() + STOP_DAYS * 86400))
                await self._tell("🤖 טלגרם הגבילה את חשבון הסריקה, אז הוספת הבוט לקבוצות ולערוצים נעצרה ל-3 ימים.")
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
        """Groups the bot is known to be in, checked again every 6 hours (it may have been removed); 2.45.0: and a group
        where one copy failed, 10 minutes later (a single file that is gone does not mean the bot is gone)."""
        now = time.time()
        rows = self.db.q("SELECT chat_id FROM bot_groups WHERE (member=1 AND checked<?) OR (member=0 AND error='copy failed' "
                         "AND checked<?) LIMIT ?", (now - CHECK_TTL, now - 600, int(limit)))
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
