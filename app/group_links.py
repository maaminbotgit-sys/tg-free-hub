"""2.47.0 /grouplinks: a link to every group and channel the bot scans, for the admin only.

* Public (it has an @name): https://t.me/<name>. Anyone can open it.
* Private: an invite link when there is one: one the admin sent with /scanlink, or the chat's own link, which the
  personal account sees only where it is the owner or an admin who may invite. Nothing is created and no link is
  changed. Without one: a t.me/c/ link that opens only for those already in the chat.
* What the personal account looked up is kept for 7 days, so the next /grouplinks is quick. While it looks, one
  message shows how far it got, in percent.
* Sent in messages (split by length) and, for a long list, also as a .txt file.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("hub.grouplinks")

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_links(
  chat_id INTEGER PRIMARY KEY, link TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', checked REAL NOT NULL DEFAULT 0
);
"""
TTL = 7 * 86400
LOOKUPS = 300                       # at most this many chats looked up live per run (the rest from what is known)
FILE_OVER = 50
ICON = {"public": "🌐", "invite": "🔑", "member": "🔒", "none": "▫️"}


class GroupLinks:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def chats(self) -> list[dict]:
        """Every scanned group and channel, with what is known about it."""
        ss = getattr(self.hub, "scansetup", None)
        if ss is not None:
            ids = ss.sources()
        else:
            ids = {int(r["chat_id"]) for r in self.db.q_side("SELECT DISTINCT chat_id FROM movie_sources WHERE src='grp' AND chat_id<0")}
            if self._has("tg_groups"):
                ids |= {int(r["chat_id"]) for r in self.db.q("SELECT chat_id FROM tg_groups WHERE chat_id<0")}
        info = {}
        if self._has("tg_groups"):
            info = {int(r["chat_id"]): dict(r) for r in self.db.q("SELECT chat_id, title, username, last_id FROM tg_groups")}
        links = {}
        if self._has("scan_links"):
            links = {int(r["chat_id"]): r["link"] for r in self.db.q("SELECT chat_id, link FROM scan_links WHERE chat_id!=0")}
        out = []
        for chat in ids:
            g = info.get(chat, {})
            out.append({"chat_id": chat, "title": g.get("title") or "", "username": (g.get("username") or "").lstrip("@"),
                        "last_id": int(g.get("last_id") or 0), "given": links.get(chat, "")})
        return out

    @staticmethod
    def member_link(chat: int, msg_id: int) -> str:
        """t.me/c/<id>/<message>: opens the chat, but only for someone who is already in it."""
        s = str(chat)
        if not s.startswith("-100"):
            return ""                                       # an old basic group: no such link
        return f"https://t.me/c/{s[4:]}/{max(1, int(msg_id or 0))}"

    def _last_msg(self, chat: int, known: int) -> int:
        if known:
            return known
        r = self.db.q_side("SELECT MAX(msg_id) m FROM movie_sources WHERE chat_id=?", (int(chat),))
        return int(r[0]["m"] or 0) if r else 0

    @staticmethod
    def _full_request(ent):
        from telethon.tl.functions.channels import GetFullChannelRequest
        return GetFullChannelRequest(ent)

    async def _look(self, chat: int) -> tuple[str, str, str]:
        """-> (link, kind, title) by the personal account: its @name now, or the chat's own invite link (owner / admin)."""
        tgu = self.hub.tguser
        c = await tgu.client()
        inp = await tgu.peer(chat)
        ent = await c.get_entity(inp)
        title = str(getattr(ent, "title", "") or "")
        name = getattr(ent, "username", None) or next(
            (u.username for u in getattr(ent, "usernames", None) or [] if getattr(u, "active", False)), None)
        if name:
            return f"https://t.me/{name}", "public", title
        perms = await c.get_permissions(ent, "me")
        if getattr(perms, "is_creator", False) or (getattr(perms, "is_admin", False) and getattr(perms, "invite_users", False)):
            full = await c(self._full_request(ent))
            inv = getattr(getattr(full, "full_chat", None), "exported_invite", None)
            link = getattr(inv, "link", "") if inv is not None else ""
            if link:
                return link, "invite", title
        return "", "", title

    async def collect(self, progress=None) -> list[dict]:
        rows = await asyncio.to_thread(self.chats)
        cache = {int(r["chat_id"]): dict(r) for r in self.db.q("SELECT * FROM group_links")}
        tgu = getattr(self.hub, "tguser", None)
        can_look = tgu is not None and tgu.configured()
        now = time.time()
        looked = 0
        todo = [r for r in rows if not r["username"] and not r["given"]
                and not (r["chat_id"] in cache and now - float(cache[r["chat_id"]]["checked"]) < TTL)]
        for r in rows:
            chat = r["chat_id"]
            if r["username"]:
                r["link"], r["kind"] = f"https://t.me/{r['username']}", "public"
                continue
            if r["given"]:
                r["link"], r["kind"] = r["given"], "invite"
                continue
            c = cache.get(chat)
            if c and now - float(c["checked"]) < TTL and c["kind"] in ("public", "invite"):
                r["link"], r["kind"] = c["link"], c["kind"]
                continue
            fresh = c and now - float(c["checked"]) < TTL
            if can_look and not fresh and looked < LOOKUPS:
                looked += 1
                try:
                    link, kind, title = await self._look(chat)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - left, gone, or a wait: the member link
                    from .tguser.governor import flood_of
                    if flood_of(e) is not None:
                        can_look = False                     # Telegram asks to wait: the rest from what is known
                    link, kind, title = "", "", ""
                if title and not r["title"]:
                    r["title"] = title
                self.db.x("INSERT OR REPLACE INTO group_links(chat_id,link,kind,checked) VALUES(?,?,?,?)",
                          (chat, link, kind or "member", now), mark_dirty=False)
                if kind:
                    r["link"], r["kind"] = link, kind
                    continue
                if progress is not None and todo:
                    await progress(min(99, int(looked * 100 / max(1, min(len(todo), LOOKUPS)))))
            link = self.member_link(chat, self._last_msg(chat, r["last_id"]))
            r["link"], r["kind"] = (link, "member") if link else ("", "none")
        order = {"public": 0, "invite": 1, "member": 2, "none": 3}
        rows.sort(key=lambda r: (order.get(r["kind"], 9), (r["title"] or "").lower()))
        return rows

    @staticmethod
    def text(rows: list[dict]) -> str:
        n = {k: sum(1 for r in rows if r["kind"] == k) for k in ICON}
        head = [f"🔗 קישורים ל-{len(rows):,} הקבוצות והערוצים שהבוט סורק",
                f"🌐 ציבוריים {n['public']:,} · 🔑 קישור הזמנה {n['invite']:,} · 🔒 נפתח רק למי שבפנים {n['member']:,}"
                + (f" · ▫️ בלי קישור {n['none']:,}" if n["none"] else "")]
        body = []
        for r in rows:
            title = (r["title"] or str(r["chat_id"])).replace("\n", " ")[:80]
            body.append(f"{ICON.get(r['kind'], '▫️')} {title}" + (f"\n{r['link']}" if r["link"] else ""))
        out = "\n".join(head) + "\n\n" + "\n\n".join(body)
        if n["member"] or n["none"]:
            out += "\n\n🔑 קישור הזמנה לקבוצה פרטית אפשר להוסיף עם ‎/scanlink, ואז הוא יופיע כאן."
        return out

    async def send(self, chat: int) -> int:
        tg = self.hub.tg
        if not features.on("group_links"):
            await tg.send_message(chat, "🔗 התכונה כבויה. להפעלה: ‎/feat group_links on")
            return 0
        msg = await tg.send_message(chat, "⏳ אוסף את הקישורים לכל הקבוצות והערוצים…")
        mid = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0
        last = [time.monotonic()]

        async def progress(pct: int):
            if mid and time.monotonic() - last[0] > 3:
                last[0] = time.monotonic()
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=mid,
                                  text=f"⏳ אוסף את הקישורים לכל הקבוצות והערוצים… {pct}%")
                except Exception:  # noqa: BLE001
                    pass
        rows = await self.collect(progress)
        if mid:
            try:
                await tg.call("deleteMessage", chat_id=chat, message_id=mid)
            except Exception:  # noqa: BLE001
                pass
        if not rows:
            await tg.send_message(chat, "🔗 עוד אין קבוצות או ערוצים שנסרקו.")
            return 0
        text = self.text(rows)
        await tg.send_message(chat, text, disable_web_page_preview=True)
        if len(rows) > FILE_OVER:
            try:
                await tg.send_document_bytes(chat, "group-links.txt", text.encode("utf-8"),
                                             caption="🔗 כל הקישורים בקובץ אחד, נוח להעתקה ולשיתוף")
            except Exception as e:  # noqa: BLE001
                log.info("group links file: %s", e)
        return len(rows)
