"""Full chronological history of a Telegram group, oldest message first.

Works with a Telethon *user* client (client.iter_messages). Written against a tiny duck-typed surface so it can
be unit-tested without Telegram:   client.iter_messages(group, reverse=True, offset_id=N, wait_time=S)  -> async iterator

What it guarantees
  * oldest -> newest: reverse=True starts from the first message ever visible to your account
  * resumable: after any interruption it continues from the last SAVED message id (nothing lost, nothing doubled)
  * rate limits: FloodWait / SlowMode waits are slept out (+1s) and the scan continues; the batch collected so far is
    saved first. Transient network / server errors are retried with exponential backoff.
  * structured output: every message becomes a GroupMessage (id, date, sender id/name, text, reply, kind) that can go
    straight to a database (the `sink`) or to FastAPI (`.to_dict()` is JSON-ready).

Limit you cannot code around: if the group hides its history from new members, Telegram only returns messages from
the moment your account joined.
"""
import asyncio
import random
import re
import time
from dataclasses import asdict, dataclass
from datetime import timezone
from typing import Awaitable, Callable


class HistoryError(Exception):
    """Fatal problem with a message that is safe to show to the user (Hebrew)."""


@dataclass
class GroupMessage:
    id: int
    date: str                      # ISO-8601 UTC, e.g. 2024-05-01T12:30:00+00:00
    ts: float                      # unix seconds (UTC)
    sender_id: int | None
    sender_name: str
    text: str
    reply_to: int | None = None
    kind: str = "text"             # text | photo | video | voice | audio | file | sticker | poll | service | other
    chat_id: int = 0
    file_name: str = ""            # file details (videos / documents) - used by the movie catalog
    size: int = 0
    mime: str = ""
    duration: int = 0
    doc_id: int = 0                # 2.32.0: Telegram's id of the file itself (the same file forwarded = the same id)
    grouped_id: int = 0            # an album: messages sent together
    width: int = 0                 # a video's size (portrait / low resolution signals)
    height: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FetchStats:
    fetched: int = 0
    stored: int = 0
    first_id: int = 0
    last_id: int = 0
    first_date: str = ""
    last_date: str = ""
    flood_waits: int = 0
    flood_seconds: int = 0
    retries: int = 0
    stopped: bool = False          # stopped on request (should_stop), not finished
    seconds: float = 0.0


# ---------------------------------------------------------------------- error classification
_FLOOD_NAMES = {"FloodWaitError", "FloodError", "SlowModeWaitError", "FloodTestPhoneWaitError", "FloodWait"}
_TRANSIENT_NAMES = {"ServerError", "TimedOutError", "RpcCallFailError", "RpcMcgetFailError", "InternalServerError",
                    "ConnectionError", "TimeoutError", "ReadTimeout", "BadGatewayError", "NetworkMigrateError"}
_FATAL_HE = {
    "ChannelPrivateError": "אין לחשבון שלך גישה לקבוצה (אינך חבר בה או שהוסרת).",
    "ChatForbiddenError": "אין לחשבון שלך גישה לקבוצה (אינך חבר בה או שהוסרת).",
    "ChannelInvalidError": "הקבוצה לא נמצאה.",
    "UsernameNotOccupiedError": "שם המשתמש של הקבוצה לא קיים.",
    "UsernameInvalidError": "שם המשתמש של הקבוצה לא תקין.",
    "InviteHashExpiredError": "קישור ההזמנה פג תוקף.",
    "ChatAdminRequiredError": "הקבוצה דורשת הרשאות מנהל לקריאת ההיסטוריה.",
    "AuthKeyUnregisteredError": "הסשן של חשבון הטלגרם כבר לא תקף. שלח /login כדי להתחבר מחדש.",
    "SessionRevokedError": "הסשן בוטל מצד טלגרם. שלח /login כדי להתחבר מחדש.",
    "UserDeactivatedError": "חשבון הטלגרם הושבת.",
    "UserDeactivatedBanError": "חשבון הטלגרם נחסם על ידי טלגרם.",
}


def flood_seconds(exc: BaseException) -> int | None:
    """Seconds to wait if `exc` is a Telegram rate-limit error (Telethon: .seconds, Pyrogram: .value), else None."""
    name = type(exc).__name__
    if name in _FLOOD_NAMES:
        for attr in ("seconds", "value", "x"):
            v = getattr(exc, attr, None)
            if isinstance(v, (int, float)) and v >= 0:
                return int(v)
        m = re.search(r"(\d+)\s*seconds?", str(exc), re.I)
        return int(m.group(1)) if m else 30
    return None


def is_transient(exc: BaseException) -> bool:
    return (isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError))
            or type(exc).__name__ in _TRANSIENT_NAMES)


def fatal_message(exc: BaseException) -> str:
    return _FATAL_HE.get(type(exc).__name__, f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------- normalisation
def _name(sender) -> str:
    if sender is None:
        return ""
    parts = [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]
    full = " ".join(p for p in parts if p)
    return full or getattr(sender, "title", None) or getattr(sender, "username", None) or ""


def _kind(m) -> str:
    if getattr(m, "action", None) is not None:
        return "service"
    for attr, kind in (("photo", "photo"), ("video", "video"), ("voice", "voice"), ("audio", "audio"),
                       ("sticker", "sticker"), ("poll", "poll"), ("document", "file")):
        if getattr(m, attr, None):
            return kind
    if getattr(m, "media", None):
        return "other"
    return "text"


def _file_info(m) -> tuple[str, int, str, int]:
    """(name, size, mime, duration) of the message's file, if any. Telethon exposes it as message.file."""
    f = getattr(m, "file", None)
    if f is None:
        return "", 0, "", 0
    try:
        return ((getattr(f, "name", None) or "")[:300], int(getattr(f, "size", None) or 0),
                (getattr(f, "mime_type", None) or "")[:80], int(getattr(f, "duration", None) or 0))
    except (TypeError, ValueError):
        return "", 0, "", 0


def _doc_info(m) -> tuple[int, int, int]:
    """(document id, width, height) of a video or file. 0s when unknown."""
    doc = getattr(m, "document", None) or getattr(getattr(m, "media", None), "document", None)
    did = 0
    try:
        did = int(getattr(doc, "id", 0) or 0)
    except (TypeError, ValueError):
        did = 0
    w = h = 0
    for a in getattr(doc, "attributes", None) or []:
        if getattr(a, "w", None) and getattr(a, "h", None):
            try:
                w, h = int(a.w), int(a.h)
            except (TypeError, ValueError):
                pass
            break
    return did, w, h


def normalize_message(m, chat_id: int = 0) -> GroupMessage:
    d = m.date
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    d = d.astimezone(timezone.utc)
    text = getattr(m, "message", None)
    if text is None:
        text = getattr(m, "text", "") or ""
    kind = _kind(m)
    fname, size, mime, dur = _file_info(m) if kind in ("video", "file", "audio", "other") else ("", 0, "", 0)
    did, w, h = _doc_info(m) if kind in ("video", "file", "audio", "other") else (0, 0, 0)
    try:
        gid = int(getattr(m, "grouped_id", 0) or 0)
    except (TypeError, ValueError):
        gid = 0
    return GroupMessage(
        id=int(m.id), date=d.isoformat(), ts=d.timestamp(),
        sender_id=getattr(m, "sender_id", None), sender_name=_name(getattr(m, "sender", None)),
        text=text, reply_to=getattr(m, "reply_to_msg_id", None), kind=kind, chat_id=chat_id,
        file_name=fname, size=size, mime=mime, duration=dur, doc_id=did, grouped_id=gid, width=w, height=h)


# ---------------------------------------------------------------------- the scan
Sink = Callable[[list[GroupMessage]], Awaitable[int | None]]


async def fetch_all_group_history(
    client,
    group,
    *,
    sink: Sink | None = None,
    chat_id: int = 0,
    start_after_id: int = 0,
    batch_size: int = 200,
    batch_pause: float = 0.5,
    max_retries: int = 8,
    max_flood_waits: int = 200,
    progress: Callable[[FetchStats], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    sleep: Callable[[float], Awaitable] = asyncio.sleep,
    collect: bool = False,
) -> tuple[FetchStats, list[GroupMessage]]:
    """Scan `group` from the oldest message to the newest.

    sink            async callback that receives each batch (list[GroupMessage]) and should persist it. Returns the
                    number of NEW rows (optional) so stats.stored is accurate.
    start_after_id  resume point: only messages with id > this are fetched (0 = from the very beginning).
    collect         also return every message in memory (fine for small groups, avoid for huge ones).
    Returns (stats, collected_messages_or_[]).
    """
    stats = FetchStats()
    collected: list[GroupMessage] = []
    batch: list[GroupMessage] = []
    last_saved = start_after_id                 # the resume point only moves forward AFTER a successful flush
    t0 = time.time()
    retries = 0

    async def flush() -> None:
        nonlocal last_saved
        if not batch:
            return
        if sink is not None:
            new = await sink(list(batch))
            stats.stored += len(batch) if new is None else int(new)
        else:
            stats.stored += len(batch)
        last_saved = batch[-1].id
        if collect:
            collected.extend(batch)
        batch.clear()
        if progress:
            progress(stats)

    while True:
        resume_from = max(last_saved, batch[-1].id if batch else 0)
        try:
            async for m in client.iter_messages(group, reverse=True, offset_id=resume_from, wait_time=batch_pause):
                msg = normalize_message(m, chat_id)
                if msg.id <= resume_from:       # defensive: never go backwards or repeat after a resume
                    continue
                batch.append(msg)
                resume_from = msg.id
                stats.fetched += 1
                if not stats.first_id:
                    stats.first_id, stats.first_date = msg.id, msg.date
                stats.last_id, stats.last_date = msg.id, msg.date
                if len(batch) >= batch_size:
                    await flush()
                    retries = 0                 # progress was made: the retry budget is renewed
                    if should_stop and should_stop():
                        stats.stopped = True
                        break
            break                               # iterator exhausted: reached the newest message
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - classified below
            wait = flood_seconds(e)
            if wait is not None:
                stats.flood_waits += 1
                stats.flood_seconds += wait + 1
                from .. import features as _f
                if stats.flood_waits > max_flood_waits or not _f.on("scan_speed_adapt"):
                    raise HistoryError("טלגרם הגבילה את הקצב יותר מדי פעמים. נסה שוב מאוחר יותר.") from e
                await flush()                   # save what we have BEFORE sleeping
                await sleep(wait + 1 + random.random())
                continue
            if is_transient(e):
                retries += 1
                stats.retries += 1
                if retries > max_retries:
                    raise HistoryError(f"שגיאת רשת חוזרת ({type(e).__name__}). הסריקה נשמרה ואפשר להמשיך.") from e
                await flush()
                await sleep(min(2 ** retries, 60))
                continue
            await flush()                       # keep the progress even on a fatal error
            raise HistoryError(fatal_message(e)) from e

    await flush()
    stats.seconds = round(time.time() - t0, 2)
    return stats, collected
