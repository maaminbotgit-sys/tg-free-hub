"""fast_replies (2.31.0): the bot feels faster.

* Connections to Telegram stay open (keep-alive of 2 minutes instead of httpx's 5 seconds), so an answer after a pause
  does not pay a new TLS handshake every time.
* A button that takes more than a moment is answered at once (the spinner on the button stops); the real answer
  follows. A popup that was meant for that button and came too late is sent as a short message instead (only alerts).
* "typing…" appears when an answer takes more than a moment.
* A watchdog measures how long the bot's loop was blocked (that is what makes every answer slow); the worst recent
  delays are shown in "⚙️ רץ עכשיו" and in the log, with what ran then.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

from . import features

log = logging.getLogger("fast")

KEY = "fast_replies"
ACK_AFTER = 0.35
TYPING_AFTER = 0.5
KEEPALIVE = 120


def http_limits():
    """httpx limits with a long keep-alive (None when httpx is a stub without Limits)."""
    try:
        import httpx
        return httpx.Limits(max_connections=64, max_keepalive_connections=40, keepalive_expiry=KEEPALIVE)
    except Exception:  # noqa: BLE001
        return None


def http2_ok() -> bool:
    try:
        import h2  # noqa: F401
        return True
    except ImportError:
        return False


def make_client():
    """2.39.0: one shared client for Telegram and TMDB - HTTP/2 when the h2 package is there (one connection carries
    many requests at once), keep-alive of 2 minutes, up to 64 connections."""
    import httpx
    lim = http_limits()
    try:
        kw = {"limits": lim, "timeout": 30} if lim is not None else {}
        if http2_ok():
            kw["http2"] = True
        return httpx.AsyncClient(**kw)
    except TypeError:
        return httpx.AsyncClient()


class FastAck:
    """Early answers to buttons, and "typing…" for slow answers."""

    def __init__(self, tg):
        self.tg = tg
        self.cbs: dict[str, dict] = {}

    # ------------------------------------------------------------------ buttons
    def begin_callback(self, cb_id: str | None, chat) -> asyncio.Task | None:
        if not cb_id or not features.on(KEY):
            return None
        st = {"chat": chat, "done": False, "early": False, "t": time.monotonic()}
        self.cbs[cb_id] = st
        if len(self.cbs) > 500:
            for k in list(self.cbs)[:200]:
                self.cbs.pop(k, None)

        async def later():
            await asyncio.sleep(ACK_AFTER)
            if st["done"]:
                return
            st["done"] = st["early"] = True
            try:
                await self.tg.call("answerCallbackQuery", callback_query_id=cb_id)
            except Exception:  # noqa: BLE001 - an old button: nothing to answer
                pass
        return asyncio.create_task(later())

    def end_callback(self, cb_id: str | None, task: asyncio.Task | None) -> None:
        if task is not None and not task.done():
            task.cancel()
        if cb_id:
            self.cbs.pop(cb_id, None)

    async def intercept(self, params: dict):
        """Called by TG.call for answerCallbackQuery. -> (handled, result)."""
        cb_id = params.get("callback_query_id")
        st = self.cbs.get(cb_id) if cb_id else None
        if st is None:
            return False, None
        if st["early"]:
            if st["done"] and params.get("text") and params.get("show_alert"):
                st["early"] = False                                 # once
                try:
                    await self.tg.send_message(st["chat"], "ℹ️ " + str(params["text"])[:300])
                except Exception:  # noqa: BLE001
                    pass
            return True, True
        st["done"] = True
        return False, None

    # ------------------------------------------------------------------ typing
    def typing_later(self, chat) -> asyncio.Task | None:
        if not chat or not features.on(KEY):
            return None

        async def later():
            await asyncio.sleep(TYPING_AFTER)
            try:
                await self.tg.call("sendChatAction", chat_id=chat, action="typing")
            except Exception:  # noqa: BLE001
                pass
        return asyncio.create_task(later())


class LoopWatch:
    """How long the event loop was blocked (a long sync job freezes every answer)."""

    def __init__(self, every: float = 0.5):
        self.every = every
        self.worst: deque = deque(maxlen=20)
        self.total_lag = 0.0
        self.samples = 0
        self.current = None                   # fn() -> str: what runs now (for the log)

    async def run(self) -> None:
        while True:
            t0 = time.monotonic()
            await asyncio.sleep(self.every)
            lag = time.monotonic() - t0 - self.every
            self.samples += 1
            if lag > 0.25:
                self.total_lag += lag
                what = ""
                try:
                    what = self.current() if self.current else ""
                except Exception:  # noqa: BLE001
                    pass
                self.worst.append({"t": time.time(), "lag": round(lag, 2), "what": what})
                if lag > 1.0:
                    log.warning("event loop blocked for %.1fs (%s)", lag, what or "?")

    def status(self) -> dict:
        recent = [w for w in self.worst if time.time() - w["t"] < 3600]
        return {"blocked_last_hour": len(recent), "worst": max((w["lag"] for w in recent), default=0.0),
                "recent": list(recent)[-5:]}
