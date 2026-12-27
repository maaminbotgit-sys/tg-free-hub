"""2.51.0 /botlinks: a link to every group and channel the bot itself is in, as an admin or as a member.

A bot cannot ask Telegram for the list of its chats, so the list is built from what the bot knows: the storage places
(main, private, adult, genres, the storage channel), the source groups it joined (bot_join_groups), the chats it got
files in, and what an earlier /botlinks found. For each one the bot asks Telegram (getChat, getChatMember) whether it is
still there and with what role, then picks a link:

* Public (it has an @name): https://t.me/<name>.
* The chat's own invite link, when Telegram shows it to the bot.
* Where the bot is an admin that may invite: a new invite link of its own (an extra one; no other link is changed). It is
  kept, so the next /botlinks gives the same one.
* Otherwise a t.me/c/ link that opens only for those already in the chat.
What was looked up is kept for a day. One message shows how far it got, in percent.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features
from .telegram import TGError

log = logging.getLogger("hub.botlinks")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_links(
  chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT '', own TEXT NOT NULL DEFAULT '', checked REAL NOT NULL DEFAULT 0
);
"""
TTL = 86400
FILE_OVER = 40
ROLE = {"admin": "👑", "member": "👤"}
KIND = {"public": "🌐", "invite": "🔑", "member": "🔒", "none": "▫️"}


class BotLinks:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.db.conn.executescript(SCHEMA)
        self.sleep = asyncio.sleep

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def chats(self) -> list[int]:
        """Every chat the bot may be in, from what it knows."""
        ids: set[int] = set()
        posts = getattr(self.hub, "vault_posts", None)
        if posts is not None:
            try:
                ids |= {int(t["chat_id"]) for t in posts.targets()}
            except Exception as e:  # noqa: BLE001
                log.info("bot links targets: %s", e)
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            ids.add(int(v.chat_id()))
        if self._has("bot_groups"):
            ids |= {int(r["chat_id"]) for r in self.db.q("SELECT chat_id FROM bot_groups WHERE member=1")}
        if self._has("files"):
            ids |= {int(r["chat_id"]) for r in self.db.q_side("SELECT DISTINCT chat_id FROM files WHERE chat_id<0")}
        ids |= {int(r["chat_id"]) for r in self.db.q("SELECT chat_id FROM bot_links WHERE role!=''")}
        return sorted(c for c in ids if c < 0)

    @staticmethod
    def member_link(chat: int) -> str:
        s = str(chat)
        return f"https://t.me/c/{s[4:]}/1" if s.startswith("-100") else ""

    async def _me(self) -> int:
        try:
            me = await self.hub.tg.call("getMe")
        except TGError:
            return 0
        return int((me or {}).get("id") or 0) if isinstance(me, dict) else 0

    async def look(self, chat: int, me_id: int, known: dict | None = None) -> dict:
        """-> {"chat_id", "title", "role" (admin / member / ""), "link", "kind", "own"} from Telegram, now."""
        tg = self.hub.tg
        out = {"chat_id": chat, "title": "", "role": "", "link": "", "kind": "none", "own": (known or {}).get("own", "")}
        try:
            info = await tg.call("getChat", chat_id=chat)
        except TGError:
            return out                                       # the bot is not there (any more)
        info = info if isinstance(info, dict) else {}
        out["title"] = str(info.get("title") or "")
        try:
            m = await tg.call("getChatMember", chat_id=chat, user_id=me_id)
        except TGError:
            m = {}
        m = m if isinstance(m, dict) else {}
        st = m.get("status")
        if st in ("creator", "administrator"):
            out["role"] = "admin"
        elif st == "member" or (st == "restricted" and m.get("is_member")):
            out["role"] = "member"
        if not out["role"]:
            return out
        name = info.get("username") or next((u for u in info.get("active_usernames") or [] if u), "")
        if name:
            out["link"], out["kind"] = f"https://t.me/{name}", "public"
        elif info.get("invite_link"):
            out["link"], out["kind"] = info["invite_link"], "invite"
        elif out["own"]:
            out["link"], out["kind"] = out["own"], "invite"
        elif out["role"] == "admin" and (st == "creator" or m.get("can_invite_users")):
            try:
                r = await tg.call("createChatInviteLink", chat_id=chat, name="links")
                link = (r or {}).get("invite_link", "") if isinstance(r, dict) else ""
            except TGError as e:
                log.info("bot links invite %s: %s", chat, e)
                link = ""
            if link:
                out["link"], out["kind"], out["own"] = link, "invite", link
        if not out["link"]:
            link = self.member_link(chat)
            out["link"], out["kind"] = (link, "member") if link else ("", "none")
        return out

    async def collect(self, progress=None, fresh: bool = False) -> list[dict]:
        ids = await asyncio.to_thread(self.chats)
        cache = {int(r["chat_id"]): dict(r) for r in self.db.q("SELECT * FROM bot_links")}
        me_id = await self._me()
        now = time.time()
        rows = []
        for i, chat in enumerate(ids):
            c = cache.get(chat)
            if c and not fresh and now - float(c["checked"]) < TTL:
                r = c
            else:
                r = await self.look(chat, me_id, c)
                self.db.x("INSERT OR REPLACE INTO bot_links(chat_id,title,link,kind,role,own,checked) VALUES(?,?,?,?,?,?,?)",
                          (chat, r["title"], r["link"], r["kind"], r["role"], r["own"], now), mark_dirty=False)
                await self.sleep(0.05)
                if progress is not None:
                    await progress(min(99, int((i + 1) * 100 / max(1, len(ids)))))
            if r["role"]:
                rows.append(dict(r))
        rows.sort(key=lambda r: (0 if r["role"] == "admin" else 1, (r["title"] or "").lower()))
        return rows

    @staticmethod
    def text(rows: list[dict]) -> str:
        admin = [r for r in rows if r["role"] == "admin"]
        member = [r for r in rows if r["role"] == "member"]
        out = [f"🔗 הקבוצות והערוצים שהבוט נמצא בהם: {len(rows):,}",
               f"👑 מנהל ב-{len(admin):,} · 👤 חבר ב-{len(member):,}",
               "🌐 ציבורי · 🔑 קישור הזמנה · 🔒 נפתח רק למי שכבר בפנים"]
        for head, part in (("👑 מנהל", admin), ("👤 חבר", member)):
            if not part:
                continue
            out += ["", head]
            for r in part:
                title = (r["title"] or str(r["chat_id"])).replace("\n", " ")[:80]
                out.append(f"{KIND.get(r['kind'], '▫️')} {title}" + (f"\n{r['link']}" if r["link"] else ""))
        return "\n".join(out)

    async def send(self, chat: int, fresh: bool = False) -> int:
        tg = self.hub.tg
        if not features.on("group_links"):
            await tg.send_message(chat, "🔗 התכונה כבויה. להפעלה: ‎/feat group_links on")
            return 0
        msg = await tg.send_message(chat, "⏳ בודק באילו קבוצות וערוצים הבוט נמצא…")
        mid = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0
        last = [time.monotonic()]

        async def progress(pct: int):
            if mid and time.monotonic() - last[0] > 3:
                last[0] = time.monotonic()
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=mid, text=f"⏳ בודק באילו קבוצות וערוצים הבוט נמצא… {pct}%")
                except Exception:  # noqa: BLE001
                    pass
        rows = await self.collect(progress, fresh)
        if mid:
            try:
                await tg.call("deleteMessage", chat_id=chat, message_id=mid)
            except Exception:  # noqa: BLE001
                pass
        if not rows:
            await tg.send_message(chat, "🔗 לא מצאתי קבוצות או ערוצים שהבוט נמצא בהם.")
            return 0
        text = self.text(rows)
        await tg.send_message(chat, text, disable_web_page_preview=True)
        if len(rows) > FILE_OVER:
            try:
                await tg.send_document_bytes(chat, "bot-groups.txt", text.encode("utf-8"), caption="🔗 כל הקישורים בקובץ אחד")
            except Exception as e:  # noqa: BLE001
                log.info("bot links file: %s", e)
        return len(rows)
