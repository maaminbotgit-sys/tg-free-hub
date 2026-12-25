"""Big files (up to 2GB) over MTProto with Telethon and the BOT's own token (2.31.0, mtproto_telethon).

Before 2.31.0 this used pyrogram, which was never installed (and its repository is archived since December 2024), so
every file over 50MB was cut into parts. Telethon is already a requirement of the bot (the account reader), and it
signs in as the bot with the same token: no account, no phone. It needs TG_API_ID and TG_API_HASH (my.telegram.org).

* The bot's session is kept in the database, encrypted (one sign-in, not one per restart: Telegram limits sign-ins).
* `send_big` uploads in parts of 512KB and returns a dict shaped like a Bot API message, plus the chat and message id
  where the file now lives (that is what the link cache and the storage group keep: copyMessage works for any size).
* A chat the bot never saw in this session is reached by its id with access hash 0, which Telegram allows for bots.
"""
from __future__ import annotations

import asyncio
import logging
import os

log = logging.getLogger("mtproto")

_client = None
_locks: dict = {}
_factory = None          # tests: a fake Telethon client
_session_store = None    # (get, set) for the encrypted session string
PART_KB = 512
STALL_TICKS, TICK = 30, 10.0      # 2.40.6: 5 minutes with no new part = stuck (counted in ticks: a busy bot is not a stuck upload)
START_TIMEOUT = 120


def install(factory=None, session_store=None) -> None:
    """factory(session_str) -> client (tests). session_store: (get() -> str, set(str))."""
    global _factory, _session_store, _client
    _factory = factory
    _session_store = session_store
    _client = None


def available() -> bool:
    if _factory is not None:
        return True
    try:
        import telethon  # noqa: F401
        return True
    except ImportError:
        return False


def configured(api_id: int, api_hash: str) -> bool:
    from .. import features
    return bool(api_id and api_hash) and available() and features.on("mtproto_telethon")


async def client(api_id: int, api_hash: str, bot_token: str):
    global _client
    loop = asyncio.get_running_loop()
    lock = _locks.get(id(loop))
    if lock is None:
        _locks.clear()
        lock = _locks[id(loop)] = asyncio.Lock()
    async with lock:
        if _client is not None:
            return _client
        saved = ""
        if _session_store:
            try:
                saved = _session_store[0]() or ""
            except Exception:  # noqa: BLE001
                saved = ""
        if _factory is not None:
            c = _factory(saved)
        else:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            c = TelegramClient(StringSession(saved or None), int(api_id), api_hash)
            c.flood_sleep_threshold = 60
        try:
            await asyncio.wait_for(c.start(bot_token=bot_token), START_TIMEOUT)
        except asyncio.TimeoutError:
            try:
                await c.disconnect()
            except Exception:  # noqa: BLE001
                pass
            raise TimeoutError("החיבור לטלגרם (MTProto) לא נפתח בזמן") from None
        if _session_store:
            try:
                s = c.session.save()
                if s and s != saved:
                    _session_store[1](s)
            except Exception as e:  # noqa: BLE001
                log.info("bot session not saved: %s", e)
        _client = c
        return c


async def reset() -> None:
    global _client
    c, _client = _client, None
    if c is not None:
        try:
            await c.disconnect()
        except Exception:  # noqa: BLE001
            pass


async def peer(c, chat_id: int):
    """The input peer of a Bot API chat id (-100… channels and supergroups, positive users, negative small groups)."""
    try:
        return await c.get_input_entity(chat_id)
    except Exception:  # noqa: BLE001 - not in the session's cache: bots may use access hash 0
        pass
    try:
        from telethon.tl.types import InputPeerChannel, InputPeerChat, InputPeerUser
    except ImportError:
        return chat_id
    cid = int(chat_id)
    if cid <= -1000000000000:
        return InputPeerChannel(channel_id=-cid - 1000000000000, access_hash=0)
    if cid < 0:
        return InputPeerChat(chat_id=-cid)
    return InputPeerUser(user_id=cid, access_hash=0)


async def _probe(path: str) -> tuple[int, int, int]:
    """(duration, width, height) of a video, 0s when unknown."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
            "-of", "default=noprint_wrappers=1", path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except (OSError, asyncio.TimeoutError):
        return 0, 0, 0
    vals = dict(line.split("=", 1) for line in out.decode(errors="replace").splitlines() if "=" in line)
    try:
        return int(float(vals.get("duration", 0) or 0)), int(vals.get("width", 0) or 0), int(vals.get("height", 0) or 0)
    except ValueError:
        return 0, 0, 0


def _as_bot_message(m, chat_id: int, path: str, as_video: bool) -> dict:
    """A Telethon message -> the parts of a Bot API message the rest of the bot reads."""
    f = getattr(m, "file", None)
    file_id = ""
    try:
        from telethon import utils
        file_id = utils.pack_bot_file_id(getattr(m, "media", None)) or ""
    except Exception:  # noqa: BLE001 - only a hint: the copy by message id is what is kept
        file_id = ""
    field = "video" if as_video else "document"
    return {"message_id": int(getattr(m, "id", 0) or 0), "chat": {"id": chat_id},
            field: {"file_id": file_id, "file_unique_id": str(getattr(f, "id", "") or ""),
                    "file_name": getattr(f, "name", None) or os.path.basename(path),
                    "file_size": int(getattr(f, "size", 0) or os.path.getsize(path)),
                    "mime_type": getattr(f, "mime_type", None) or ""},
            "via_mtproto": True}


async def send_big(api_id: int, api_hash: str, bot_token: str, chat_id: int, path: str, caption: str = "",
                   as_video: bool = False, topic: int | None = None, progress=None) -> dict:
    """Upload one file of up to 2GB to chat_id (and to a forum topic). progress(done_bytes, total_bytes)."""
    c = await client(api_id, api_hash, bot_token)
    ent = await peer(c, chat_id)
    kw: dict = {"caption": (caption or "")[:1000], "force_document": not as_video, "part_size_kb": PART_KB}
    moved = [0]

    async def on_part(done, total):
        moved[0] += 1
        if progress is not None:
            r = progress(done, total)
            if asyncio.iscoroutine(r):
                await r
    kw["progress_callback"] = on_part
    if topic:
        kw["reply_to"] = int(topic)
    if as_video:
        dur, w, h = await _probe(path)
        kw["supports_streaming"] = True
        try:
            from telethon.tl.types import DocumentAttributeVideo
            kw["attributes"] = [DocumentAttributeVideo(duration=dur, w=w, h=h, supports_streaming=True)]
        except ImportError:
            pass
    task = asyncio.ensure_future(c.send_file(ent, path, **kw))
    seen, still = 0, 0
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=TICK)
            still = still + 1 if moved[0] == seen else 0
            seen = moved[0]
            if still >= STALL_TICKS and not task.done():
                raise TimeoutError("ההעלאה לטלגרם נעצרה באמצע")
    except BaseException:
        task.cancel()
        await asyncio.wait({task}, timeout=5)
        if still >= STALL_TICKS:
            await reset()                                 # the next try opens a new connection
        raise
    m = task.result()
    return _as_bot_message(m, chat_id, path, as_video)


async def iter_range(c, media, start: int = 0, end: int | None = None, chunk: int = 512 * 1024):
    """Bytes start..end (inclusive) of a Telegram file, read with client `c` in aligned parts (Telegram wants offsets
    that are multiples of 4KB; parts of 512KB are). Nothing is written to disk."""
    start = max(0, int(start))
    aligned = start - start % chunk
    skip = start - aligned
    remaining = None if end is None else max(0, int(end) - start + 1)
    n = None if remaining is None else -(-(skip + remaining) // chunk)
    if remaining == 0:
        return
    async for part in c.iter_download(media, offset=aligned, limit=n, chunk_size=chunk, request_size=chunk):
        b = bytes(part)
        if skip:
            b, skip = b[skip:], 0
        if remaining is not None:
            b = b[:remaining]
            remaining -= len(b)
        if b:
            yield b
        if remaining == 0:
            break


async def message_media(c, chat_id: int, msg_id: int):
    ent = await peer(c, chat_id)
    msg = await c.get_messages(ent, ids=int(msg_id))
    if not msg or not getattr(msg, "media", None):
        raise FileNotFoundError("ההודעה עם הקובץ לא נמצאה")
    return msg
