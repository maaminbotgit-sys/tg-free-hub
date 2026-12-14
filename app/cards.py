"""Live cards and tidy screens: one message per operation instead of a stream of messages.

- live(): a card that re-renders itself every 3 seconds (group scans, the movie catalog, downloads, APK builds...)
  until the operation ends. Telegram does not allow more than about one edit per second in a chat, so edits are
  spaced per chat and paused for everyone when Telegram asks to wait (429).
- screen(): menus and answers to buttons edit the message whose button was pressed. A screen sent as a new message
  replaces the previous screen of that chat, so the chat keeps only the newest one.
- clean(): "🧹 ניקוי הצ'אט" deletes the bot's screens and notices from the last 48 hours (Telegram's limit for
  deleting). Files, AI answers and the results of finished operations stay.

Only private chats are tracked: messages in channels (the storage channels) are never recorded and never deleted.
"""
import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import time
from typing import NamedTuple

from .telegram import TGError

log = logging.getLogger("cards")

REFRESH = 3.0                  # seconds between two refreshes of a live card
CHAT_GAP = 1.05                # Telegram: about one edit per second in the same chat
DELETE_WINDOW = 48 * 3600 - 300
CARD_TTL = 12 * 3600           # a card that still "runs" after 12 hours stops refreshing (the job is surely stuck)
KEEP_METHODS = {"sendDocument", "sendVideo", "sendAudio", "sendVoice", "sendAnimation", "copyMessage", "forwardMessage"}

# the button press being handled right now: its message may be edited in place by the first screen() of the handler
origin: contextvars.ContextVar[dict | None] = contextvars.ContextVar("card_origin", default=None)


class Frame(NamedTuple):
    text: str
    rows: list | None = None
    done: bool = False


def begin(chat: int | None, mid: int | None = None) -> dict:
    """Called by the bot for every update. `mid` is the message whose button was pressed (None for typed messages)."""
    ctx = {"chat": chat, "mid": mid, "used": False, "task": asyncio.current_task(), "shown": set(), "at": time.time()}
    origin.set(ctx)
    return ctx


def bar(p: float, cells: int = 10) -> str:
    p = min(max(p, 0.0), 1.0)
    full = int(round(p * cells))
    return "▰" * full + "▱" * (cells - full) + f" {int(p * 100)}%"


def clock(seconds: float) -> str:
    s = int(max(seconds, 0))
    h, rem = divmod(s, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


def about(seconds: float) -> str:
    """"נשאר בערך ..." in plain Hebrew."""
    s = int(seconds)
    if s < 60:
        return "פחות מדקה"
    if s < 3600:
        return f"{max(1, round(s / 60))} דק׳"
    h, m = divmod(round(s / 60), 60)
    return f"{h} שע׳" + (f" ו-{m} דק׳" if m and h < 10 else "")


def _sig(text: str, rows) -> str:
    return hashlib.sha1((text + json.dumps(rows or [], ensure_ascii=False, sort_keys=True)).encode()).hexdigest()


class Cards:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.loops: dict[tuple[int, int], asyncio.Task] = {}
        self.keys: dict[str, tuple[int, int]] = {}
        self.wake: dict[tuple[int, int], asyncio.Event] = {}
        self.shown: dict[tuple[int, int], str] = {}
        self.screens: dict[int, int] = {}
        self._chat_at: dict[int, float] = {}
        self._pause_until = 0.0
        self._pruned = 0.0
        try:
            hub.tg.on_sent = self._on_sent
        except AttributeError:
            pass

    @property
    def tg(self):
        return self.hub.tg

    # ------------------------------------------------------------------ bookkeeping
    def record(self, chat: int, mid: int | None, kind: str = "msg", keep: bool = False) -> None:
        if not mid or not isinstance(chat, int) or chat <= 0:      # private chats only
            return
        self.db.x("INSERT INTO bot_msgs(chat_id,msg_id,ts,kind,keep) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(chat_id,msg_id) DO UPDATE SET kind=excluded.kind, keep=MAX(bot_msgs.keep, excluded.keep)",
                  (chat, int(mid), time.time(), kind, 1 if keep else 0), mark_dirty=False)
        now = time.time()
        if now - self._pruned > 3600:
            self._pruned = now
            self.db.x("DELETE FROM bot_msgs WHERE ts<?", (now - DELETE_WINDOW,), mark_dirty=False)

    def _on_sent(self, method: str, params: dict, result) -> None:
        mid = (result or {}).get("message_id") if isinstance(result, dict) else None
        chat = params.get("chat_id")
        if isinstance(chat, int) and chat > 0 and mid:
            row = self.db.one("SELECT kind FROM bot_msgs WHERE chat_id=? AND msg_id=?", (chat, mid))
            if not row:                                   # cards and screens record themselves (with their kind)
                self.record(chat, mid, "file" if method in KEEP_METHODS else "msg", keep=method in KEEP_METHODS)

    def keep(self, chat: int, mid: int | None) -> None:
        if mid:
            self.db.x("UPDATE bot_msgs SET keep=1 WHERE chat_id=? AND msg_id=?", (chat, mid), mark_dirty=False)

    def kind_of(self, chat: int, mid: int | None) -> str:
        if not mid:
            return ""
        row = self.db.one("SELECT kind FROM bot_msgs WHERE chat_id=? AND msg_id=?", (chat, mid))
        return row["kind"] if row else ""

    # ------------------------------------------------------------------ low level
    async def send(self, chat: int, text: str, rows=None, *, kind: str = "msg", keep: bool = False, **kw) -> int | None:
        if rows is not None:
            kw["reply_markup"] = {"inline_keyboard": rows}
        m = await self.tg.send_message(chat, text, **kw)
        mid = m.get("message_id") if isinstance(m, dict) else None
        if mid:
            self.record(chat, mid, kind, keep)
            self.shown[(chat, mid)] = _sig(text, rows)
        return mid

    async def _gap(self, chat: int) -> None:
        now = time.monotonic()
        wait = max(self._pause_until - now, self._chat_at.get(chat, 0) + CHAT_GAP - now, 0)
        if wait:
            await asyncio.sleep(wait)
        self._chat_at[chat] = time.monotonic()

    async def edit(self, chat: int, mid: int | None, text: str, rows=None, *, force: bool = False,
                   wait: bool = True) -> bool:
        """True when the message shows `text` now (also when it already did). False when it cannot be edited
        (deleted, a photo, too old). wait=False: an answer to a button press, it does not queue behind refreshes."""
        if not mid:
            return False
        sig = _sig(text, rows)
        if not force and self.shown.get((chat, mid)) == sig:
            return True
        if wait:
            await self._gap(chat)
        else:
            self._chat_at[chat] = time.monotonic()
        try:
            await self.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text[:4096],
                               reply_markup={"inline_keyboard": rows or []})
        except TGError as e:
            d = (e.description or "").lower()
            if "not modified" in d:
                self.shown[(chat, mid)] = sig
                return True
            if e.code == 429:
                self._pause_until = time.monotonic() + (getattr(e, "retry_after", 0) or 5) + 0.5
                return True                                # not a failure: the next round tries again
            return False
        self.shown[(chat, mid)] = sig
        return True

    async def delete(self, chat: int, *mids) -> None:
        ids = sorted({int(m) for m in mids if m})
        if not ids:
            return
        for k in [(chat, m) for m in ids]:
            self.stop(k)
            self.shown.pop(k, None)
        for i in range(0, len(ids), 100):
            part = ids[i:i + 100]
            try:
                await self.tg.call("deleteMessages", chat_id=chat, message_ids=part)
            except TGError:
                for m in part:                               # older servers: one by one
                    try:
                        await self.tg.call("deleteMessage", chat_id=chat, message_id=m)
                    except TGError:
                        pass
        self.db.x(f"DELETE FROM bot_msgs WHERE chat_id=? AND msg_id IN ({','.join('?' * len(ids))})", (chat, *ids),
                  mark_dirty=False)
        for c, m in list(self.screens.items()):
            if c == chat and m in ids:
                self.screens.pop(c, None)

    async def delete_later(self, chat: int, mid: int | None, seconds: float) -> None:
        if not mid:
            return

        async def go():
            await asyncio.sleep(seconds)
            await self.delete(chat, mid)
        asyncio.create_task(go())

    # ------------------------------------------------------------------ screens
    def _origin(self, chat: int) -> dict | None:
        ctx = origin.get()
        if not ctx or ctx["chat"] != chat or ctx["used"] or not ctx["mid"]:
            return None
        if ctx["task"] is not asyncio.current_task() or time.time() - ctx["at"] > 30:
            return None                                    # a background task started by the handler: never edits
        return ctx

    async def screen(self, chat: int, text: str, rows=None) -> int | None:
        """Show a screen: edit the message whose button was pressed, or send a new message that replaces the
        previous screen of this chat."""
        ctx = origin.get()
        if not ctx or ctx["task"] is not asyncio.current_task() or ctx["chat"] != chat:
            # not an answer to the user's own action (a background task): a plain message that replaces nothing
            return await self.send(chat, text, rows, kind="msg")
        o = self._origin(chat)
        if o and self.kind_of(chat, o["mid"]) == "screen":
            o["used"] = True
            k = (chat, o["mid"])
            self.stop(k)                                   # a live card that became a screen stops refreshing
            if await self.edit(chat, o["mid"], text, rows, wait=False):
                self.db.x("UPDATE bot_msgs SET kind='screen', keep=0 WHERE chat_id=? AND msg_id=?", k, mark_dirty=False)
                o["shown"].add(o["mid"])
                self.screens[chat] = o["mid"]
                return o["mid"]
        elif o:
            o["used"] = True
        mid = await self.send(chat, text, rows, kind="screen")
        old = self.screens.get(chat)
        if mid:
            self.screens[chat] = mid
            ctx["shown"].add(mid)
        if old and old != mid and old not in ctx["shown"] and self.kind_of(chat, old) == "screen":
            await self.delete(chat, old)
        return mid

    async def drop_screen(self, chat: int) -> None:
        old = self.screens.pop(chat, None)
        if old:
            await self.delete(chat, old)

    # ------------------------------------------------------------------ live cards
    def live(self, chat: int, mid: int | None, render, *, key: str | None = None, every: float | None = None,
             title: str = "") -> None:
        """Refresh the message every `every` seconds (default: REFRESH, 3) with render() -> Frame (may be async)
        until frame.done."""
        if not mid:
            return
        every = REFRESH if every is None else every
        k = (chat, mid)
        self.stop(k)
        if key:
            old = self.keys.get(key)
            if old and old != k:
                self.stop(old)
            self.keys[key] = k
        if isinstance(chat, int) and chat > 0:
            self.db.x("INSERT OR REPLACE INTO live_cards(chat_id,msg_id,title,started) VALUES(?,?,?,?)",
                      (chat, mid, title[:120], time.time()), mark_dirty=False)
        ev = asyncio.Event()
        self.wake[k] = ev
        t = asyncio.create_task(self._loop(k, render, every, ev))
        self.loops[k] = t

        def gone(_t, k=k, t=t):
            if self.loops.get(k) is t:
                self.loops.pop(k, None)
                self.wake.pop(k, None)
        t.add_done_callback(gone)

    async def _loop(self, k, render, every: float, ev: asyncio.Event) -> None:
        chat, mid = k
        fails, started = 0, time.time()
        try:
            while True:
                fr = render()
                if inspect.isawaitable(fr):
                    fr = await fr
                ok = await self.edit(chat, mid, fr.text, fr.rows)
                if fr.done:
                    break
                fails = 0 if ok else fails + 1
                if fails >= 3 or time.time() - started > CARD_TTL:    # the user deleted it, or it is stuck
                    break
                ev.clear()
                try:
                    await asyncio.wait_for(ev.wait(), every)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a card must never take the bot down
            log.warning("live card %s stopped: %s", k, e)
        finally:
            self.db.x("DELETE FROM live_cards WHERE chat_id=? AND msg_id=?", k, mark_dirty=False)

    def poke(self, key_or_k) -> None:
        """Refresh now instead of waiting for the next round (an operation just ended)."""
        k = self.keys.get(key_or_k) if isinstance(key_or_k, str) else key_or_k
        ev = self.wake.get(k) if k else None
        if ev:
            ev.set()

    def stop(self, k) -> None:
        t = self.loops.pop(k, None)
        self.wake.pop(k, None)
        if t and t is not asyncio.current_task():
            t.cancel()
            self.db.x("DELETE FROM live_cards WHERE chat_id=? AND msg_id=?", k, mark_dirty=False)

    def bound(self, key: str) -> tuple[int, int] | None:
        return self.keys.get(key)

    async def finish(self, key: str, text: str, rows=None, *, repost: bool = False) -> int | None:
        """The final state of the card bound to `key` (stops its refreshing). repost=True: the card moves to the
        bottom of the chat as a new message (so the phone shows a notification), the old one is deleted.
        Returns the message id, or None when no card is bound to `key`."""
        k = self.keys.pop(key, None)
        if not k:
            return None
        chat, mid = k
        self.stop(k)
        if not repost and await self.edit(chat, mid, text, rows, force=True):
            self.keep(chat, mid)
            return mid
        new = await self.send(chat, text, rows, kind="card", keep=True)
        if new and new != mid:
            await self.delete(chat, mid)
        return new

    async def orphans(self) -> int:
        """After a restart: cards that were refreshing say that they stopped (instead of spinning forever)."""
        rows = self.db.q("SELECT * FROM live_cards")
        for r in rows:
            title = (r["title"] or "פעולה").replace("⏳", "").replace("🕒", "").strip()
            try:
                await self.tg.call("editMessageText", chat_id=r["chat_id"], message_id=r["msg_id"],
                                   text=f"⚠️ {title}\nהופסק כי הבוט הופעל מחדש. אפשר להתחיל שוב.",
                                   reply_markup={"inline_keyboard": []})
            except TGError:
                pass
        self.db.x("DELETE FROM live_cards", mark_dirty=False)
        return len(rows)

    # ------------------------------------------------------------------ "🧹 ניקוי הצ'אט"
    async def clean(self, chat: int, keep_mid: int | None = None) -> int:
        cutoff = time.time() - DELETE_WINDOW
        running = {m for (c, m) in self.loops if c == chat}
        ids = [r["msg_id"] for r in self.db.q("SELECT msg_id FROM bot_msgs WHERE chat_id=? AND keep=0 AND ts>?",
                                               (chat, cutoff))
               if r["msg_id"] not in running and r["msg_id"] != keep_mid]
        await self.delete(chat, *ids)
        self.db.x("DELETE FROM bot_msgs WHERE chat_id=? AND ts<=?", (chat, cutoff), mark_dirty=False)
        return len(ids)
