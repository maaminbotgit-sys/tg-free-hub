"""Your own Telegram account (a "user client", Telethon) used to read groups you are a member of.

SECURITY: a session string is a full login to your Telegram account. It is read from TG_USER_SESSION or stored
ENCRYPTED in the database (/setsession). Never put it in git. Use it only for groups you belong to.
"""
import asyncio
import time
import logging
import re

from ..security import decrypt, encrypt
from . import store
from .history import FetchStats, HistoryError, fetch_all_group_history, normalize_message

log = logging.getLogger("tguser")
META_KEY = "tg_user_session_enc"


class TgUserError(Exception):
    """Safe-to-show (Hebrew) error."""


class TgUser:
    def __init__(self, hub, client_factory=None, meta_key: str = META_KEY, env_session: bool = True):
        self.hub = hub
        self.s = hub.s
        self.meta_key = meta_key                # 2.32.0: a second account (scan_account) keeps its own session
        self.env_session = env_session
        self._factory = client_factory          # tests inject a fake client here
        self._client = None
        self._lock = asyncio.Lock()
        self.live_chats: set[int] = set()

    # ------------------------------------------------------------------ session
    def session_string(self) -> str:
        if self.env_session and self.s.tg_user_session:
            return self.s.tg_user_session
        raw = self.hub.db.meta_get(self.meta_key, "")
        return decrypt(self.s.secret_key, raw) if raw else ""

    def configured(self) -> bool:
        return bool(self.s.tg_api_id and self.s.tg_api_hash and self.session_string())

    def set_session(self, session: str) -> None:
        session = session.strip()
        if len(session) < 40 or " " in session:
            raise TgUserError("זה לא נראה כמו מחרוזת סשן. הדרך הקלה: שלח /login וחבר את החשבון ישירות מהבוט.")
        self.hub.db.meta_set(self.meta_key, encrypt(self.s.secret_key, session))
        self._client = None

    def clear_session(self) -> None:
        self.hub.db.meta_set(self.meta_key, "")
        self._client = None

    def make_client(self, session: str = ""):
        """A Telethon client for `session` (empty = a brand-new login). Tests inject a fake through the factory."""
        if not (self.s.tg_api_id and self.s.tg_api_hash):
            raise TgUserError("חסרים api_id ו-api_hash. שלח /setapi או /login.")
        if self._factory:
            return self._factory(session)
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
        except ImportError:
            raise TgUserError("הספרייה telethon לא מותקנת בשרת (pip install telethon).") from None
        return TelegramClient(StringSession(session or None), self.s.tg_api_id, self.s.tg_api_hash)

    async def client(self):
        async with self._lock:
            if self._client is not None:
                return self._client
            if not (self.s.tg_api_id and self.s.tg_api_hash):
                raise TgUserError("חסרים TG_API_ID ו-TG_API_HASH (מ-my.telegram.org).")
            session = self.session_string()
            if not session:
                raise TgUserError("אין חיבור לחשבון הטלגרם. שלח /login וחבר אותו מהבוט.")
            c = self.make_client(session)
            await c.connect()
            if not await c.is_user_authorized():
                raise TgUserError("הסשן כבר לא מחובר. שלח /login כדי להתחבר מחדש.")
            gov = getattr(self.hub, "governor", None)
            from .. import features as _f
            if gov is not None and _f.on("tg_governor"):          # 2.31.0: every request of the account, one pace
                gov.wrap(c)
            self._client = c
            return c

    async def status(self) -> dict:
        try:
            me = await (await self.client()).get_me()
        except TgUserError as e:
            return {"connected": False, "error": str(e)}
        except Exception as e:  # noqa: BLE001
            return {"connected": False, "error": f"{type(e).__name__}: {e}"}
        name = " ".join(x for x in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if x)
        return {"connected": True, "name": name, "username": getattr(me, "username", "") or "", "id": me.id}

    # ------------------------------------------------------------------ groups
    async def list_groups(self, limit: int = 60, scan: int = 300) -> list[dict]:
        """The account's groups and channels (newest activity first). scan: how many dialogs to look through."""
        c = await self.client()
        out = []
        async for d in c.iter_dialogs(limit=scan):
            if getattr(d, "is_group", False) or getattr(d, "is_channel", False):
                ent = getattr(d, "entity", None)
                out.append({"id": d.id, "title": d.name or "", "channel": bool(getattr(d, "is_channel", False)
                                                                              and not getattr(d, "is_group", False)),
                            "username": getattr(ent, "username", "") or "",
                            "members": getattr(ent, "participants_count", None)})
                if len(out) >= limit:
                    break
        return out

    async def resolve(self, ref):
        """ref: numeric id, @username, t.me link, or a title seen in the dialog list. Returns (entity, chat_id, title)."""
        c = await self.client()
        ref = str(ref).strip()
        target = int(ref) if ref.lstrip("-").isdigit() else ref
        try:
            ent = await c.get_entity(target)
        except Exception as e:  # noqa: BLE001
            raise TgUserError(f"לא מצאתי את הקבוצה '{ref}': {type(e).__name__}") from e
        chat_id = ent.id
        if self._factory:                      # a stand-in client (tests): its objects are not real Telegram types
            chat_id = getattr(ent, "chat_id", ent.id)
        else:
            try:
                from telethon import utils
                chat_id = utils.get_peer_id(ent)
            except ImportError:
                if ref.lstrip("-").isdigit():
                    chat_id = int(ref)
        title = getattr(ent, "title", None) or getattr(ent, "first_name", "") or ref
        return ent, chat_id, title

    async def join(self, link: str) -> tuple[int, str]:
        """Join a group or channel by its t.me link (an invite link or a public @name). -> (chat id, title)."""
        c = await self.client()
        m = re.search(r"t\.me/(?:joinchat/|\+)([\w-]+)", link)
        try:
            if m:
                from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
                try:
                    res = await c(ImportChatInviteRequest(m.group(1)))
                    chat = res.chats[0]
                except Exception as e:  # noqa: BLE001 - already a member: read the invite
                    if "already" not in str(e).lower() and "UserAlreadyParticipant" not in type(e).__name__:
                        raise
                    inv = await c(CheckChatInviteRequest(m.group(1)))
                    chat = getattr(inv, "chat", None)
                    if chat is None:
                        raise
            else:
                name = re.search(r"t\.me/(?:s/)?([A-Za-z0-9_]{4,})", link)
                if not name:
                    raise TgUserError("זה לא קישור לקבוצה או לערוץ.")
                from telethon.tl.functions.channels import JoinChannelRequest
                ent = await c.get_entity(name.group(1))
                await c(JoinChannelRequest(ent))
                chat = ent
        except TgUserError:
            raise
        except ImportError:
            raise TgUserError("הספרייה telethon לא מותקנת בשרת.") from None
        except Exception as e:  # noqa: BLE001
            n = type(e).__name__
            if "Expired" in n or "Invalid" in n:
                raise TgUserError("הקישור לא בתוקף (פג תוקף או שגוי).") from e
            if "Channels" in n and "TooMuch" in n:
                raise TgUserError("החשבון כבר חבר במספר המרבי של קבוצות וערוצים (500, או 1000 עם Premium).") from e
            if "Request" in n and "Sent" in n:
                raise TgUserError("נשלחה בקשת הצטרפות. אחרי שמנהל הקבוצה יאשר, אפשר להוסיף אותה כמקור.") from e
            raise TgUserError(f"לא הצלחתי להצטרף ({n}).") from e
        try:
            from telethon import utils
            cid = utils.get_peer_id(chat)
        except Exception:  # noqa: BLE001
            cid = getattr(chat, "id", 0)
        title = getattr(chat, "title", "") or ""
        store.upsert_group(self.hub.db, cid, title, getattr(chat, "username", "") or "")
        return cid, title

    async def counters(self, chat_id: int) -> dict:
        """search_counters (2.32.0): how many videos, files, songs and photos a group has - one request."""
        c = await self.client()
        ent = await self.peer(chat_id)
        try:
            from telethon.tl.functions.messages import GetSearchCountersRequest
            from telethon.tl.types import (InputMessagesFilterDocument, InputMessagesFilterMusic,
                                           InputMessagesFilterPhotos, InputMessagesFilterVideo)
        except ImportError:
            return {}
        flt = {"video": InputMessagesFilterVideo(), "doc": InputMessagesFilterDocument(), "music": InputMessagesFilterMusic(),
               "photo": InputMessagesFilterPhotos()}
        res = await c(GetSearchCountersRequest(peer=ent, filters=list(flt.values())))
        out = {}
        for name, r in zip(flt, res):
            out[name] = int(getattr(r, "count", 0) or 0)
        return out

    async def search_all(self, q: str, limit: int = 20) -> list[dict]:
        """ondemand_search (2.32.0): one search in all the account's chats at once, videos and files only."""
        c = await self.client()
        try:
            from telethon.tl.types import InputMessagesFilterDocument, InputMessagesFilterVideo
            filters = [InputMessagesFilterVideo(), InputMessagesFilterDocument()]
        except ImportError:
            filters = [None]
        out, seen = [], set()
        for flt in filters:
            async for m in c.iter_messages(None, search=q, filter=flt, limit=limit):
                cid = getattr(m, "chat_id", None) or 0
                key = (cid, int(m.id))
                if key in seen:
                    continue
                seen.add(key)
                g = normalize_message(m, cid)
                if not g.file_name and not g.size:
                    continue
                chat = getattr(m, "chat", None)
                out.append({"chat_id": cid, "msg_id": g.id, "title": getattr(chat, "title", "") or "", "name": g.file_name,
                            "size": g.size, "duration": g.duration, "text": g.text[:300], "msg": g})
            if len(out) >= limit:
                break
        return out[:limit]

    # ------------------------------------------------------------------ the sync
    async def sync_group(self, ref, progress=None, should_stop=None, pause: float = 0.5,
                         sleep=asyncio.sleep) -> tuple[FetchStats, dict]:
        """Fetch the whole history (or only what is new since the last run). Safe to run again and again."""
        c = await self.client()
        ent, chat_id, title = await self.resolve(ref)
        db = self.hub.db
        store.upsert_group(db, chat_id, title, getattr(ent, "username", "") or "")
        from .. import features as _f
        start = store.last_id(db, chat_id) if _f.on("scan_resume") else 0      # scan_resume: go on from the last message

        async def sink(batch):
            return store.insert_batch(db, chat_id, batch)

        stats, _ = await fetch_all_group_history(
            c, ent, sink=sink, chat_id=chat_id, start_after_id=start, batch_pause=pause,
            progress=progress, should_stop=should_stop, sleep=sleep)
        if not stats.stopped:
            store.mark_complete(db, chat_id)
        self.live_chats.add(chat_id)
        await self.enable_live()
        return stats, store.group(db, chat_id)

    # ------------------------------------------------------------------ movie catalog helpers
    async def peer(self, chat_id: int):
        """Input entity for a chat id. A string session keeps no entity cache, so after a restart the dialog list is
        read once to learn the access hashes."""
        c = await self.client()
        try:
            return await c.get_input_entity(chat_id)
        except (ValueError, TypeError, KeyError):
            if not getattr(self, "_dialogs_loaded", False):
                self._dialogs_loaded = True
                async for _ in c.iter_dialogs(limit=None):
                    pass
            try:
                return await c.get_input_entity(chat_id)
            except (ValueError, TypeError, KeyError):
                raise TgUserError("החשבון שלך כבר לא רואה את הקבוצה (יצאת ממנה או שהיא נמחקה).") from None

    CHECKPOINT_EVERY = 5          # batches of 200 between two saves of where the scan is (b.1)

    async def scan_media(self, chat_id: int, progress=None, sleep=asyncio.sleep, on_flood=None, full: bool = False,
                         on_batch=None) -> int:
        """Read only the videos and files of a group (fast: Telegram filters on its side) and store their details.
        2.39.0 (b.1): no 1-second wait between requests (wait_time=0: FloodWait is handled as asked, flood_seconds);
        full pages; read from the OLDEST unread up (reverse), so the mark saved every few batches is always safe and a
        crash goes on from there, also in a scan of the whole history; the two filters (photos+videos, files) run
        together; each batch is one executemany in one transaction, off the event loop. on_flood(seconds) -> the
        seconds to wait (the caller's limiter shrinks); full=True starts from the beginning (the mark is reset first).
        Returns how many rows changed."""
        c = await self.client()
        ent = await self.peer(chat_id)
        try:
            from telethon.tl.types import InputMessagesFilterDocument, InputMessagesFilterPhotoVideo
            # 2.32.0: videos AND photos (a poster with a caption just before a file names it), and files (mkv sent as a
            # document). A new mark ("pv"): the photos of the past are read once too.
            filters = [("pv", InputMessagesFilterPhotoVideo()), ("doc", InputMessagesFilterDocument())]
        except ImportError:                       # tests: a fake client without filters
            filters = [("all", None)]
        db = self.hub.db
        totals = {"changed": 0, "seen": 0, "updated": 0}

        def flush(batch):
            res = store.upsert_media(db, chat_id, batch, count=False)
            return res

        async def one(tag, flt):
            mark = f"media_scan:{chat_id}:{tag}"
            if full:
                db.meta_set(mark, "0")
            top = int(db.meta_get(mark, "0") or 0)
            batch: list = []
            nb = 0
            while True:
                try:
                    async for m in c.iter_messages(ent, filter=flt, min_id=top, reverse=True, wait_time=0, limit=None):
                        msg = normalize_message(m, chat_id)
                        batch.append(msg)
                        totals["seen"] += 1
                        if len(batch) >= 200:
                            part, batch = batch, []
                            totals["changed"] += await asyncio.to_thread(flush, part)
                            top = max([top] + [x.id for x in part])
                            nb += 1
                            if nb % self.CHECKPOINT_EVERY == 0:          # where it is: a crash goes on from here
                                db.meta_set(mark, str(top))
                            if progress:
                                progress(totals["seen"])
                            if on_batch is not None:
                                on_batch(len(part))
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    from .history import flood_seconds, is_transient
                    wait = flood_seconds(e)
                    if wait is None and not is_transient(e):
                        raise HistoryError(f"סריקת הקבצים נכשלה: {type(e).__name__}") from e
                    if batch:
                        part, batch = batch, []
                        totals["changed"] += await asyncio.to_thread(flush, part)
                        top = max([top] + [x.id for x in part])
                    db.meta_set(mark, str(top))
                    w = float(wait if wait is not None else 10)
                    if on_flood is not None and wait is not None:
                        try:
                            w = float(on_flood(wait))
                        except Exception:  # noqa: BLE001
                            pass
                    await sleep(w + 1)              # exactly as asked (+1 s), then on from the mark (repeats are upserts)
            if batch:
                totals["changed"] += await asyncio.to_thread(flush, batch)
                top = max([top] + [x.id for x in batch])
                if on_batch is not None:
                    on_batch(len(batch))
            db.meta_set(mark, str(top))

        await asyncio.gather(*(one(tag, flt) for tag, flt in filters))
        await asyncio.to_thread(store.recount, db, chat_id)
        db.meta_set(f"media_scan_at:{chat_id}", str(time.time()))
        self.last_scan = dict(totals)
        return totals["changed"]

    async def scan_music(self, chat_id: int, progress=None, sleep=asyncio.sleep) -> list[dict]:
        """The song files of a group (Telegram filters them on its side, fast). Only new ones since the last scan.
        Returns [{msg_id, title, performer, duration, name, size, mime}]."""
        c = await self.client()
        ent = await self.peer(chat_id)
        try:
            from telethon.tl.types import InputMessagesFilterMusic
            flt = InputMessagesFilterMusic()
        except ImportError:                       # tests: a fake client without filters
            flt = None
        db = self.hub.db
        mark = f"music_scan:{chat_id}"
        start = int(db.meta_get(mark, "0") or 0)
        out: list[dict] = []
        top = start
        while True:
            try:
                async for m in c.iter_messages(ent, filter=flt, min_id=start, wait_time=1):
                    if getattr(m, "voice", None) or not (getattr(m, "audio", None) or getattr(m, "document", None)):
                        continue
                    f = getattr(m, "file", None)
                    if f is None:
                        continue
                    top = max(top, int(m.id))
                    out.append({"msg_id": int(m.id), "title": getattr(f, "title", None) or "",
                                "performer": getattr(f, "performer", None) or "",
                                "duration": int(getattr(f, "duration", None) or 0), "name": getattr(f, "name", None) or "",
                                "size": int(getattr(f, "size", None) or 0), "mime": getattr(f, "mime_type", None) or ""})
                    if progress and len(out) % 100 == 0:
                        progress(f"נמצאו {len(out):,} קובצי שמע בקבוצה")
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                from .history import flood_seconds, is_transient
                wait = flood_seconds(e)
                if wait is None and not is_transient(e):
                    raise HistoryError(f"סריקת השירים נכשלה: {type(e).__name__}") from e
                if progress:
                    progress(f"⏳ טלגרם ביקשה להמתין {int(wait or 10)} שניות, ממשיך אוטומטית")
                await sleep((wait or 10) + 1)
                start = top                       # go on from where it stopped
        db.meta_set(mark, str(top))
        return out

    async def _bot_peer(self):
        if getattr(self, "_bot_ent", None) is None:
            me = await self.hub.tg.call("getMe")
            self._bot_ent = await (await self.client()).get_input_entity("@" + me["username"])
        return self._bot_ent

    async def bridge(self, chat_id: int, msg_id: int, tag: str) -> int:
        """Re-send a group file to the bot from your own account, by reference (nothing is downloaded or uploaded,
        any size works). The bot recognizes `tag` in the caption and keeps the file in its library from then on.
        Returns the id of the message on YOUR side (to hide it afterwards)."""
        c = await self.client()
        ent = await self.peer(chat_id)
        msg = await c.get_messages(ent, ids=msg_id)
        if not msg or not getattr(msg, "media", None):
            raise TgUserError("ההודעה עם הקובץ כבר לא קיימת בקבוצה.")
        caption = (tag + "\n" + (getattr(msg, "message", "") or ""))[:1000]
        try:
            sent = await c.send_file(await self._bot_peer(), msg.media, caption=caption)
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            if "Forward" in name or "Protected" in name or "noforwards" in str(e).lower():
                raise TgUserError("הקבוצה חוסמת העברה ושמירה של התוכן שלה (תוכן מוגן), ולכן אי אפשר לשלוח ממנה את הקובץ.") from e
            raise TgUserError(f"לא הצלחתי להעביר את הקובץ מהקבוצה ({name}).") from e
        return getattr(sent, "id", 0)

    async def hide_own(self, msg_id: int) -> None:
        """Delete the bridged copy on your side only (the bot keeps its copy, so it can still send the file)."""
        try:
            await (await self.client()).delete_messages(await self._bot_peer(), [msg_id], revoke=False)
        except Exception as e:  # noqa: BLE001
            log.info("hide bridged message failed: %s", e)

    async def thumb(self, chat_id: int, msg_id: int) -> bytes | None:
        """The small preview picture Telegram keeps for a video (used as a poster when TMDB has none)."""
        c = await self.client()
        msg = await c.get_messages(await self.peer(chat_id), ids=msg_id)
        if not msg or not getattr(msg, "media", None):
            return None
        data = await c.download_media(msg, file=bytes, thumb=-1)
        return data or None

    # ------------------------------------------------------------------ live: keep it current while running
    async def enable_live(self) -> None:
        """New messages in synced groups are stored as they arrive (so history stays current)."""
        if self._factory or not self.live_chats:
            return
        try:
            from telethon import events
        except ImportError:
            return
        c = await self.client()
        if getattr(self, "_live_handler", None):
            c.remove_event_handler(self._live_handler)

        async def on_new(event):
            try:
                chat_id = event.chat_id
                gx = getattr(self.hub, "groups", None)
                if chat_id in self.live_chats and event.message and not (gx and gx.paused(chat_id)):
                    msg = normalize_message(event.message, chat_id)
                    store.insert_batch(self.hub.db, chat_id, [msg])
                    if gx:
                        await gx.on_new_message(chat_id, event.message, msg)      # channel_forward_rules
                    g2 = getattr(self.hub, "g2", None)
                    if g2 is not None:
                        await g2.on_live(chat_id, msg)                              # 2.32.0 live_all_sources
            except Exception:  # noqa: BLE001 - never let a bad message kill the listener
                log.exception("live store failed")

        self._live_handler = on_new
        c.add_event_handler(on_new, events.NewMessage(chats=list(self.live_chats)))

    async def resume_live(self) -> None:
        """After a restart: keep every already-synced group current again."""
        if not self.configured():
            return
        ids = {g["chat_id"] for g in store.groups(self.hub.db)}
        g2 = getattr(self.hub, "g2", None)
        if g2 is not None:
            from .. import features as _f
            if _f.on("live_all_sources"):
                ids |= g2.live_ids()                    # 2.32.0: music groups too
        if ids:
            self.live_chats |= ids
            try:
                await self.enable_live()
            except Exception as e:  # noqa: BLE001
                log.warning("resume_live failed: %s", e)

    async def autosync(self, admin_id: int) -> None:
        """On startup: scan every group listed in TG_SYNC_GROUPS (and keep already-synced groups live)."""
        if not self.s.tg_sync_groups:
            return
        if not self.configured():
            await self.hub.tg.send_message(admin_id, "ℹ️ הוגדרו קבוצות לסנכרון (TG_SYNC_GROUPS) אבל חסר סשן או "
                                                      "TG_API_ID/TG_API_HASH. ראה TGUSER_HE.md.")
            return
        for ref in self.s.tg_sync_groups:
            try:
                self.hub.jobs.start_sync(admin_id, ref)
            except Exception as e:  # noqa: BLE001
                await self.hub.tg.send_message(admin_id, f"⚠️ לא התחלתי סנכרון של {ref}: {e}")


def summary_he(stats: FetchStats, g: dict) -> str:
    def d(x):
        return x[:10] if x else "?"
    lines = [f"✅ סנכרון הסתיים: {g['title'] or g['chat_id']}",
             f"📥 הודעות חדשות: {stats.stored:,} (סה״כ במאגר: {g['total']:,})",
             f"📅 מ-{d(stats.first_date)} עד {d(stats.last_date)}" if stats.fetched else "📅 לא היו הודעות חדשות"]
    if stats.flood_waits:
        lines.append(f"⏳ טלגרם האטה אותנו {stats.flood_waits} פעמים (סה״כ {stats.flood_seconds} שניות המתנה), והסריקה המשיכה לבד")
    if stats.retries:
        lines.append(f"🔁 {stats.retries} ניסיונות חוזרים אחרי שגיאות רשת")
    lines.append(f"⏱ {stats.seconds:.0f} שניות")
    return "\n".join(lines)
