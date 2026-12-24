"""tg_governor (2.31.0): one pace for every request of the Telegram account (scans, search, forwards, joins).

* Every request of the account's Telethon client passes through `acquire()` (the client is wrapped once).
* The pace goes up slowly while Telegram is quiet, and is cut by half when Telegram asks to slow down (FloodWait).
* A wait of more than 5 minutes stops everything: every request of the account is refused until the wait is over,
  and the admins (and 📣 in the storage group) are told when it stops and when it goes on.
* Telethon's own silent sleep on short waits is switched off, so every wait is seen here; a wait of up to a
  minute is waited out (the whole account pauses) and the request is sent again.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("governor")

START_RATE = 3.0          # requests a second
MIN_RATE = 0.5
MAX_RATE = 12.0
STEP_UP = 0.25            # every quiet half minute
HALT_AFTER = 300          # seconds of FloodWait that stop everything
SHORT_WAIT = 60           # a shorter wait is waited out here and the request is sent again


class GovernorHalted(Exception):
    """Safe to show: Telegram asked for a long wait, the account rests."""


def flood_of(exc: BaseException) -> int | None:
    secs = getattr(exc, "seconds", None)
    if secs is None and "flood" in type(exc).__name__.lower():
        secs = getattr(exc, "value", None)
    try:
        return int(secs) if secs is not None else None
    except (TypeError, ValueError):
        return None


class Governor:
    def __init__(self, notify=None, now=time.monotonic, sleep=asyncio.sleep):
        self.rate = START_RATE
        self.notify = notify                  # async fn(text) - admins + 📣
        self.now = now
        self.sleep = sleep
        self.next_at = 0.0
        self.pause_until = 0.0
        self.halted_until = 0.0
        self.last_flood = 0.0
        self.last_up = 0.0
        self.requests = 0
        self.floods = 0
        self._lock: asyncio.Lock | None = None
        self._lock_loop = None
        self.on_restricted = None             # 2.40.0: async fn(where) - PEER_FLOOD / a restricted account (app/speed.py)

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
        return self._lock

    # ------------------------------------------------------------------
    def halted(self) -> bool:
        return self.now() < self.halted_until

    def status(self) -> dict:
        now = self.now()
        return {"rate": round(self.rate, 2), "requests": self.requests, "floods": self.floods,
                "paused_for": max(0, int(self.pause_until - now)), "halted_for": max(0, int(self.halted_until - now))}

    async def acquire(self) -> None:
        if self.halted():
            left = int(self.halted_until - self.now())
            raise GovernorHalted(f"טלגרם ביקשה מהחשבון להמתין עוד כ-{max(1, left // 60)} דקות. הכול נעצר עד אז, כדי לשמור על החשבון.")
        async with self._get_lock():
            now = self.now()
            if now - self.last_flood > 30 and now - self.last_up > 30 and self.rate < MAX_RATE:
                self.rate = min(MAX_RATE, self.rate + STEP_UP)
                self.last_up = now
            at = max(self.next_at, self.pause_until, now)
            self.next_at = at + 1.0 / self.rate
            wait = at - now
        if wait > 0:
            await self.sleep(wait)
        self.requests += 1

    async def on_flood(self, seconds: int, where: str = "") -> None:
        now = self.now()
        self.floods += 1
        self.last_flood = now
        self.rate = max(MIN_RATE, self.rate / 2)
        self.pause_until = max(self.pause_until, now + seconds + 1)
        log.warning("FloodWait %ss (%s); pace now %.2f/s", seconds, where, self.rate)
        if seconds > HALT_AFTER:
            first = not self.halted()
            self.halted_until = max(self.halted_until, now + seconds + 5)
            if first and self.notify:
                mins = max(1, seconds // 60)
                try:
                    await self.notify(f"⛔️ טלגרם ביקשה מהחשבון להמתין {mins} דקות ({where or 'בקשה'}).\n"
                                      "כל הסריקות, החיפושים, ההעתקות וההצטרפויות של החשבון נעצרו עד אז. "
                                      "כשההמתנה תסתיים אודיע, והעבודה תמשיך לבד.")
                except Exception:  # noqa: BLE001
                    pass
                asyncio.get_running_loop().create_task(self._resume_note(seconds + 5))

    async def _resume_note(self, after: float) -> None:
        await self.sleep(after)
        if not self.halted() and self.notify:
            try:
                await self.notify("✅ ההמתנה של טלגרם הסתיימה. החשבון חוזר לעבוד בקצב זהיר.")
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ wrapping a Telethon client
    def wrap(self, client) -> None:
        """Every request of this client goes through the governor (Telethon: client(request) -> client._call)."""
        if getattr(client, "_gov_wrapped", False):
            return
        orig = getattr(client, "_call", None)
        if orig is None:
            return
        gov = self

        async def gated(*args, **kwargs):
            for attempt in range(3):
                await gov.acquire()                   # also waits out a pause that a FloodWait started
                try:
                    return await orig(*args, **kwargs)
                except Exception as e:  # noqa: BLE001
                    secs = flood_of(e)
                    if secs is None:
                        if gov.on_restricted is not None:        # 2.40.0: PEER_FLOOD stops every bulk transfer
                            from ..speed import is_restricted
                            if is_restricted(e):
                                req = args[1] if len(args) > 1 else kwargs.get("request")
                                try:
                                    await gov.on_restricted(type(req).__name__ if req is not None else "")
                                except Exception:  # noqa: BLE001
                                    pass
                        raise
                    req = args[1] if len(args) > 1 else kwargs.get("request")
                    await gov.on_flood(secs, type(req).__name__ if req is not None else "")
                    if secs > HALT_AFTER:                 # everything stops: said in Hebrew, not as a crash
                        raise GovernorHalted(f"טלגרם ביקשה מהחשבון להמתין {max(1, secs // 60)} דקות. הכול נעצר עד אז, "
                                             "כדי לשמור על החשבון.") from e
                    if secs > SHORT_WAIT or attempt == 2:
                        raise
            raise RuntimeError("unreachable")

        client._call = gated
        try:
            client.flood_sleep_threshold = 0          # every wait comes back here instead of a silent sleep
        except Exception:  # noqa: BLE001
            pass
        client._gov_wrapped = True
