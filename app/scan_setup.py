"""2.45.0 scan_follow: the scan account gets by itself to where it has to be.

The scan account forwards only from a chat it is in, and only into a storage it is in. Just connected (/scanlogin), it
is in none of them. So:

* The storage: the bot (an admin there) makes an invite link for one person, the scan account joins with it, and in a
  channel (or a group where members may not send files) the bot lets it post: that is the only right it gets.
  Checked once a day.
* The sources: the source groups and channels with files still waiting, the most first, and only those the bot is
  not in (from those the bot copies by itself). A public one: the scan account joins by its @name. A private one: the
  personal account adds the scan account, only where it is allowed to add members, at most 10 a day (the one thing
  the personal account does here; cfg private_per_day 0 turns it off). A private chat the personal account may not add
  people to cannot be reached: /scanaccount counts them, and an invite link sent with /autojoin brings one in.
* One chat every 10 minutes, at most 25 joins a day (cfg per_day). Telegram lets one account be in 500 chats. A
  FloodWait waits; a restriction stops it for 3 days (the personal account's adds stop separately); 📣 is told once.

2.46.0: every group and channel that was scanned, not only those with files waiting (those first, then the rest; the
ones the bot copies from by itself last). A chat that asks for approval gets a join request ("requested"). Invite links
for private ones come with /scanlink (one or many, in one message); a link that asks for approval sends a request too.
Every 2 minutes the scan account's newest chats are looked at: a request that was approved, or someone who added it by
hand, is seen there, and from that moment it forwards from that chat (and 📣 says so).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import weakref

from . import features
from .telegram import TGError

log = logging.getLogger("hub.scanfollow")

KEY = "scan_follow"
SCHEMA = """
CREATE TABLE IF NOT EXISTS scan_in(
  chat_id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT '', tried REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS scan_links(
  link TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT '', chat_id INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '',
  tried REAL NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);
"""
LINK = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:joinchat/|\+)[\w-]{6,}|(?:https?://)?(?:t\.me|telegram\.me)/[A-Za-z][A-Za-z0-9_]{3,}(?![/\w])", re.I)
WATCH = 120
EVERY = 600
PER_DAY = 25
PRIVATE_PER_DAY = 10
RETRY_DAYS = 7
STOP_DAYS = 3
IN = ("in", "joined")


def _flood(e: BaseException):
    from .tguser.governor import flood_of
    for x in (e, getattr(e, "__cause__", None)):
        if x is not None and flood_of(x) is not None:
            return flood_of(x)
    return None


def _restricted(e: BaseException) -> bool:
    from .speed import is_restricted
    return any(x is not None and is_restricted(x) for x in (e, getattr(e, "__cause__", None)))


_WAITING: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def waiting_by_chat(db, ttl: float = 600) -> dict[int, int]:
    """2.47.3: files still waiting for the storage, per source chat. A long count on a big database: it runs on the
    side connection (it never holds the lock every other query waits for - that blocked the bot for 14s) and is kept
    for 10 minutes, shared by the bot joining and the scan account following."""
    got = _WAITING.get(db)
    if got and time.monotonic() - got[0] < ttl:
        return got[1]
    rows = db.q_side("SELECT s.chat_id, COUNT(*) n FROM movie_sources s WHERE s.src='grp' AND s.chat_id<0 AND NOT EXISTS "
                     "(SELECT 1 FROM vp_files f WHERE f.tkey='v' AND f.source_id=s.id) GROUP BY s.chat_id")
    out = {int(r["chat_id"]): int(r["n"]) for r in rows}
    _WAITING[db] = (time.monotonic(), out)
    return out


def forget_waiting(db) -> None:
    _WAITING.pop(db, None)


def _requested(e: BaseException) -> bool:
    return any(x is not None and (("Request" in type(x).__name__ and "Sent" in type(x).__name__) or "בקשת הצטרפות" in str(x))
               for x in (e, getattr(e, "__cause__", None)))


def _too_many(e: BaseException) -> bool:
    return any(x is not None and ("TooMuch" in type(x).__name__ or "המספר המרבי" in str(x))
               for x in (e, getattr(e, "__cause__", None)))


class ScanSetup:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(scan_in)").fetchall()}
            if "name" not in cols:                            # 2.46.0: the @name, to find it again after a restart
                self.db.conn.execute("ALTER TABLE scan_in ADD COLUMN name TEXT NOT NULL DEFAULT ''")
            self.db.conn.commit()
        self._sources: tuple[float, set[int]] = (0.0, set())

    @staticmethod
    def per_day() -> int:
        return int(features.cfg(KEY, "per_day", PER_DAY) or PER_DAY)

    @staticmethod
    def on() -> bool:
        return features.on(KEY) and features.on("scan_account")

    def su(self):
        g2 = getattr(self.hub, "g2", None)
        return getattr(g2, "scan_user", None) if g2 is not None else None

    def ready(self) -> bool:
        su = self.su()
        return su is not None and su.configured()

    # ------------------------------------------------------------------ bookkeeping
    def _day_key(self, kind: str) -> str:
        return f"scanfollow:{kind}:{features.today()}"

    def today(self, kind: str) -> int:
        return int(self.db.meta_get(self._day_key(kind), "0") or 0)

    def _count(self, kind: str) -> None:
        self.db.meta_set(self._day_key(kind), str(self.today(kind) + 1))

    def stopped(self, who: str = "scan") -> bool:
        return float(self.db.meta_get(f"scanfollow:stop:{who}", "0") or 0) > time.time()

    def _stop(self, who: str) -> None:
        self.db.meta_set(f"scanfollow:stop:{who}", str(time.time() + STOP_DAYS * 86400))

    def _mark(self, chat: int, state: str, error: str = "", name: str = "") -> None:
        self.db.x("INSERT INTO scan_in(chat_id,state,tried,error,name) VALUES(?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                  "state=excluded.state, tried=excluded.tried, error=excluded.error, name=CASE WHEN excluded.name!='' "
                  "THEN excluded.name ELSE scan_in.name END",
                  (int(chat), state, time.time(), error[:200], name[:64]), mark_dirty=False)

    def state(self, chat: int) -> str:
        r = self.db.one("SELECT state FROM scan_in WHERE chat_id=?", (int(chat),))
        return r["state"] if r else ""

    def lost(self, chat: int) -> None:
        """A forward found the scan account is not there (any more): the chat is a candidate again, and the storage is
        checked again in the next round."""
        self.db.x("DELETE FROM scan_in WHERE chat_id=?", (int(chat),), mark_dirty=False)
        self.db.meta_set("scanfollow:vault", "")

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def sources(self) -> set[int]:
        """Every group and channel that was scanned (kept for 10 minutes)."""
        t, got = self._sources
        if time.monotonic() - t < 600 and got:
            return got
        got = {int(r["chat_id"]) for r in self.db.q_side("SELECT DISTINCT chat_id FROM movie_sources WHERE src='grp' AND chat_id<0")}
        if self._has("tg_groups"):
            got |= {int(r["chat_id"]) for r in self.db.q_side("SELECT chat_id FROM tg_groups WHERE chat_id<0")}
        self._sources = (time.monotonic(), got)
        return got

    def candidates(self, limit: int = 5) -> list[int]:
        """2.46.0: every scanned group and channel. Those with the most files waiting first, then the rest, and the ones
        the bot copies from by itself last; not those it is in or asked to join, not those tried in the last week."""
        waiting = waiting_by_chat(self.db)
        done = {int(r["chat_id"]): (r["state"], float(r["tried"])) for r in self.db.q("SELECT chat_id, state, tried FROM scan_in")}
        bj = getattr(self.hub, "botjoin", None)
        now = time.time()

        def later(chat):
            return 1 if bj is not None and bj.on() and bj.member(chat) else 0
        out = []
        for chat in sorted(self.sources(), key=lambda c: (later(c), -waiting.get(c, 0), c)):
            st = done.get(chat)
            if st and (st[0] in IN or st[0] == "requested" or now - st[1] < RETRY_DAYS * 86400):
                continue
            out.append(chat)
            if len(out) >= limit:
                break
        return out

    def counts(self) -> dict:
        r = self.db.one("SELECT SUM(CASE WHEN state IN ('in','joined') THEN 1 ELSE 0 END) i, "
                        "SUM(CASE WHEN state='private' THEN 1 ELSE 0 END) p, SUM(CASE WHEN state='error' THEN 1 ELSE 0 END) e, "
                        "SUM(CASE WHEN state='requested' THEN 1 ELSE 0 END) q FROM scan_in")
        lk = self.db.one("SELECT SUM(CASE WHEN state='' THEN 1 ELSE 0 END) w, SUM(CASE WHEN state='requested' THEN 1 ELSE 0 END) q "
                         "FROM scan_links")
        return {"in": int(r["i"] or 0), "private": int(r["p"] or 0), "error": int(r["e"] or 0),
                "requested": int(r["q"] or 0) + int(lk["q"] or 0), "links": int(lk["w"] or 0),
                "sources": len(self.sources()), "today": self.today("pub") + self.today("priv")}

    # ------------------------------------------------------------------ is it there
    async def _in(self, chat: int) -> bool:
        su = self.su()
        try:
            c = await su.client()
            try:
                inp = await su.peer(chat)
            except Exception:  # noqa: BLE001 - not in its list of chats: by its @name (after a restart, or approved since)
                r = self.db.one("SELECT name FROM scan_in WHERE chat_id=?", (int(chat),))
                if not (r and r["name"]):
                    return False
                inp = await c.get_input_entity(r["name"])
            perms = await c.get_permissions(inp, "me")
        except Exception:  # noqa: BLE001 - not in it (or the chat is gone)
            return False
        return not (getattr(perms, "has_left", False) or getattr(perms, "is_banned", False))

    def _stored_name(self, chat: int) -> str:
        if not self._has("tg_groups"):
            return ""
        r = self.db.one("SELECT username FROM tg_groups WHERE chat_id=?", (int(chat),))
        return str(r["username"] or "").lstrip("@") if r else ""

    @staticmethod
    def _username(ent) -> str:
        if getattr(ent, "username", None):
            return str(ent.username)
        for u in getattr(ent, "usernames", None) or []:
            if getattr(u, "active", False) and getattr(u, "username", None):
                return str(u.username)
        return ""

    @staticmethod
    async def _personal_may_add(pc, ent) -> bool:
        from .bot_join import BotJoin
        try:
            perms = await pc.get_permissions(ent, "me")
        except Exception:  # noqa: BLE001
            return False
        if getattr(perms, "is_banned", False) or getattr(perms, "has_left", False):
            return False
        if getattr(perms, "is_creator", False):
            return True
        if getattr(perms, "is_admin", False):
            return bool(getattr(perms, "invite_users", False))
        if BotJoin.is_channel(ent):
            return False                                      # into a channel only its admins add people
        rights = getattr(ent, "default_banned_rights", None)
        return not (rights is not None and getattr(rights, "invite_users", False))

    @staticmethod
    def _import_request(phone: str):
        from telethon.tl.functions.contacts import ImportContactsRequest
        from telethon.tl.types import InputPhoneContact
        return ImportContactsRequest([InputPhoneContact(client_id=0, phone=phone, first_name="Scan", last_name="")])

    async def _scan_user_for(self, pc):
        """The scan account, as the personal account sees it (by @name, or as a contact by its number)."""
        me = await (await self.su().client()).get_me()
        if getattr(me, "username", None):
            return await pc.get_input_entity(me.username)
        r = await pc(self._import_request(str(getattr(me, "phone", "") or "")))
        users = getattr(r, "users", None) or []
        if not users:
            raise RuntimeError("the personal account cannot find the scan account")
        return users[0]

    # ------------------------------------------------------------------ one chat
    async def follow(self, chat: int) -> str:
        """-> in | joined | requested | private | error | cap | flood | stop | full"""
        if await self._in(chat):
            self._mark(chat, "in")
            return "in"
        name = self._stored_name(chat)                         # 2.46.0: the @name kept when it was scanned
        tgu = self.hub.tguser
        pc = ent = inp = None
        if not name:
            if not tgu.configured():
                self._mark(chat, "error", "no personal account to find it")
                return "error"
            try:
                pc = await tgu.client()
                inp = await tgu.peer(chat)
                try:
                    ent = await pc.get_entity(inp)
                except Exception:  # noqa: BLE001
                    ent = inp
            except Exception as e:  # noqa: BLE001
                self._mark(chat, "error", f"{type(e).__name__}: {e}")
                return "error"
            name = self._username(ent)
        if name:                                              # public: the scan account joins by itself
            if self.today("pub") >= self.per_day():
                return "cap"
            try:
                await self.su().join(f"https://t.me/{name}")
            except Exception as e:  # noqa: BLE001
                if _requested(e):                              # a chat that approves its members: the request is sent
                    self._count("pub")
                    self._mark(chat, "requested", name=name)
                    return "requested"
                return await self._failed(chat, e, "scan")
            self._count("pub")
            self._mark(chat, "joined", name=name)
            await self.on_in(chat, quiet=True)
            return "joined"
        cap = int(features.cfg(KEY, "private_per_day", PRIVATE_PER_DAY) or 0)
        if cap <= 0 or self.stopped("me") or not await self._personal_may_add(pc, ent):
            self._mark(chat, "private", "needs an invite link")
            return "private"
        if self.today("priv") >= cap:
            return "cap"
        try:
            from .bot_join import BotJoin
            user = await self._scan_user_for(pc)
            await pc(BotJoin._invite_request(inp, user))      # the personal account adds the scan account
        except Exception as e:  # noqa: BLE001
            return await self._failed(chat, e, "me")
        self._count("priv")
        if await self._in(chat):
            self._mark(chat, "joined")
            await self.on_in(chat, quiet=True)
            return "joined"
        self._mark(chat, "error", "added, not seen")
        return "error"

    async def _failed(self, chat: int, e: BaseException, who: str) -> str:
        if _flood(e) is not None:
            return "flood"
        if _restricted(e):
            self._stop(who)
            await self._tell(f"scanfollow:{who}",
                             "🧑‍💻 טלגרם הגבילה את " + ("חשבון הסריקה" if who == "scan" else "החשבון האישי")
                             + ", אז ההצטרפות שלו לקבוצות ולערוצים נעצרה ל-3 ימים.")
            return "stop"
        if _too_many(e):
            self._stop("scan")
            await self._tell("scanfollow:full", "🧑‍💻 חשבון הסריקה כבר נמצא ב-500 קבוצות וערוצים (המקסימום של טלגרם). "
                                                "כדי שייכנס לעוד, צריך להוציא אותו מקבוצות שכבר לא צריך.")
            return "full"
        if chat:
            self._mark(chat, "error", f"{type(e).__name__}: {e}")
        return "error"

    async def _tell(self, key: str, text: str) -> None:
        say = getattr(getattr(self.hub, "perf", None), "_say", None)
        if say and self.db.meta_get(key, "") != features.today():
            self.db.meta_set(key, features.today())
            try:
                await say(text)
            except Exception:  # noqa: BLE001
                pass

    async def round(self) -> dict:
        out = {"in": 0, "joined": 0, "private": 0, "error": 0, "requested": 0}
        if not self.on() or not self.ready() or self.stopped("scan"):
            return out
        r = await self.link_next()                            # links the admin sent come first
        if r in out:
            out[r] += 1
        if r in ("joined", "requested", "cap", "flood", "stop", "full"):
            return out
        for chat in await asyncio.to_thread(self.candidates, 20):
            r = await self.follow(chat)
            if r in out:
                out[r] += 1
            if r in ("joined", "requested", "cap", "flood", "stop", "full"):
                break                                         # one join at a time
        return out

    # ------------------------------------------------------------------ 2.46.0: invite links, requests, approvals
    def add_links(self, text: str) -> int:
        links = []
        for m in LINK.findall(text or ""):
            link = m if m.lower().startswith("http") else "https://" + m
            if link not in links:
                links.append(link)
        for link in links:
            self.db.x("INSERT INTO scan_links(link,state,tried) VALUES(?,?,0) ON CONFLICT(link) DO UPDATE SET state='' "
                      "WHERE scan_links.state='error'", (link, ""), mark_dirty=False)
        return len(links)

    async def link_next(self) -> str:
        row = self.db.one("SELECT link FROM scan_links WHERE state='' ORDER BY rowid LIMIT 1")
        if not row:
            return ""
        if self.today("pub") >= self.per_day():
            return "cap"
        link = row["link"]
        try:
            chat, title = await self.su().join(link)
        except Exception as e:  # noqa: BLE001
            if _requested(e):
                self._count("pub")
                self.db.x("UPDATE scan_links SET state='requested', tried=? WHERE link=?", (time.time(), link), mark_dirty=False)
                return "requested"
            r = await self._failed(0, e, "scan")
            if r == "error":
                self.db.x("UPDATE scan_links SET state='error', tried=?, error=? WHERE link=?",
                          (time.time(), f"{type(e).__name__}: {e}"[:200], link), mark_dirty=False)
            return r
        self._count("pub")
        self.db.x("UPDATE scan_links SET state='joined', chat_id=?, title=?, tried=? WHERE link=?",
                  (int(chat), str(title)[:120], time.time(), link), mark_dirty=False)
        self._mark(int(chat), "joined")
        await self.on_in(int(chat), title=str(title))
        return "joined"

    def _title(self, chat: int) -> str:
        if self._has("tg_groups"):
            r = self.db.one("SELECT title FROM tg_groups WHERE chat_id=?", (int(chat),))
            if r and r["title"]:
                return r["title"]
        return str(chat)

    async def on_in(self, chat: int, title: str = "", quiet: bool = False) -> None:
        """The scan account is in the chat now: it forwards from it at once (and 📣 is told of an approval)."""
        self._mark(chat, "in")
        vc = getattr(self.hub, "vault_copy", None)
        if vc is not None:
            vc.unskip(chat)
            vc.wake()
        if not quiet:
            await self._tell(f"scanfollow:in:{chat}", f"✅ חשבון הסריקה נכנס ל-{title or self._title(chat)} ומתחיל להעביר משם קבצים למחסן.")

    @staticmethod
    def _check_request(h: str):
        from telethon.tl.functions.messages import CheckChatInviteRequest
        return CheckChatInviteRequest(h)

    async def watch(self) -> int:
        """Every 2 minutes: the scan account's newest chats. A request that was approved, a link, or someone who added it
        by hand shows up there; from that moment it forwards from there."""
        if not (self.on() and self.ready()):
            return 0
        c = await self.su().client()
        src = await asyncio.to_thread(self.sources)
        known = {int(r["chat_id"]): r["state"] for r in self.db.q("SELECT chat_id, state FROM scan_in")}
        n = 0
        async for d in c.iter_dialogs(limit=40):
            chat = int(getattr(d, "id", 0) or 0)
            if chat in src and known.get(chat) not in IN:
                await self.on_in(chat, title=str(getattr(d, "name", "") or ""), quiet=known.get(chat) not in ("requested", "private"))
                n += 1
        for r in self.db.q("SELECT link FROM scan_links WHERE state='requested' LIMIT 20"):
            m = re.search(r"(?:joinchat/|\+)([\w-]+)", r["link"])
            if not m:
                continue
            try:
                inv = await c(self._check_request(m.group(1)))
            except Exception:  # noqa: BLE001
                continue
            chat_obj = getattr(inv, "chat", None)
            if type(inv).__name__ == "ChatInviteAlready" and chat_obj is not None:
                try:
                    from telethon import utils
                    chat = utils.get_peer_id(chat_obj)
                except Exception:  # noqa: BLE001
                    chat = int(getattr(chat_obj, "id", 0) or 0)
                title = str(getattr(chat_obj, "title", "") or "")
                self.db.x("UPDATE scan_links SET state='joined', chat_id=?, title=? WHERE link=?", (int(chat), title[:120], r["link"]),
                          mark_dirty=False)
                if known.get(int(chat)) not in IN:
                    await self.on_in(int(chat), title=title)
                    n += 1
        return n

    async def watch_loop(self) -> None:
        await asyncio.sleep(400)
        while True:
            try:
                await self.watch()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("scan watch: %s", e)
            await asyncio.sleep(WATCH)

    def missing(self, limit: int = 30) -> list[str]:
        """The private ones it cannot get into by itself, and the requests still waiting (for /scanaccount)."""
        rows = self.db.q("SELECT chat_id, state FROM scan_in WHERE state IN ('private','requested') ORDER BY state, tried DESC LIMIT ?",
                         (int(limit),))
        return [("⏳ " if r["state"] == "requested" else "🔒 ") + self._title(int(r["chat_id"])) for r in rows]

    # ------------------------------------------------------------------ the storage
    async def in_vault(self, force: bool = False) -> str:
        """-> ok | joined | none | nolink | error"""
        posts = getattr(self.hub, "vault_posts", None)
        t = posts.target("v") if posts is not None else None
        if not t or not self.ready():
            return "none"
        chat = int(t["chat_id"])
        mark = f"{chat}:{features.today()}"
        if not force and self.db.meta_get("scanfollow:vault", "") == mark:
            return "ok"
        if await self._in(chat):
            await self._may_post(chat)
            self.db.meta_set("scanfollow:vault", mark)
            return "ok"
        try:
            r = await self.hub.tg.call("createChatInviteLink", chat_id=chat, member_limit=1, name="scan account")
            link = (r or {}).get("invite_link") if isinstance(r, dict) else None
        except TGError:
            link = None
        if not link:
            await self._tell("scanfollow:nolink", "🧑‍💻 לבוט אין הרשאה להזמין משתמשים למחסן, אז חשבון הסריקה לא נכנס אליו. "
                                                  "צריך לתת לבוט את ההרשאה \"הזמנת משתמשים\" במחסן, או להוסיף את חשבון הסריקה ידנית.")
            return "nolink"
        try:
            await self.su().join(link)
        except Exception as e:  # noqa: BLE001
            log.info("scan account into the storage: %s", e)
            return "error"
        await self._may_post(chat)
        self.db.meta_set("scanfollow:vault", mark)
        return "joined"

    async def in_places(self, force: bool = False) -> dict:
        """2.50.0 fwd_all_places: the scan account also goes into the adult group and the private group (it forwards
        straight there). -> {tkey: ok | joined | nolink | error}."""
        posts = getattr(self.hub, "vault_posts", None)
        vc = getattr(self.hub, "vault_copy", None)
        out: dict[str, str] = {}
        if posts is None or vc is None or not self.ready() or not features.on("fwd_all_places"):
            return out
        for t in posts.targets():
            if t["key"] not in getattr(vc, "OWN_PLACES", ()) or t.get("layout") == "stream":
                continue
            chat = int(t["chat_id"])
            mark = f"{chat}:{features.today()}"
            key = f"scanfollow:place:{chat}"
            if not force and self.db.meta_get(key, "") == mark:
                out[t["key"]] = "ok"
                continue
            if await self._in(chat):
                await self._may_post(chat)
                self.db.meta_set(key, mark)
                out[t["key"]] = "ok"
                continue
            try:
                r = await self.hub.tg.call("createChatInviteLink", chat_id=chat, member_limit=1, name="scan account")
                link = (r or {}).get("invite_link") if isinstance(r, dict) else None
            except TGError:
                link = None
            if not link:
                out[t["key"]] = "nolink"
                continue
            try:
                await self.su().join(link)
            except Exception as e:  # noqa: BLE001
                log.info("scan account into %s: %s", t["key"], e)
                out[t["key"]] = "error"
                continue
            await self._may_post(chat)
            self.db.meta_set(key, mark)
            out[t["key"]] = "joined"
        return out

    async def _may_post(self, chat: int) -> None:
        """In a channel only admins post; in a group, members when the group lets them send files. Only then the bot
        makes the scan account an admin, with the one right that lets it post and nothing else."""
        try:
            me = await (await self.su().client()).get_me()
            info = await self.hub.tg.call("getChat", chat_id=chat)
        except Exception:  # noqa: BLE001
            return
        uid = int(getattr(me, "id", 0) or 0)
        if not uid or not isinstance(info, dict):
            return
        if info.get("type") == "channel":
            params = {"can_post_messages": True}
        else:
            p = info.get("permissions") or {}
            if all(p.get(k, True) for k in ("can_send_messages", "can_send_documents", "can_send_videos")):
                return
            params = {"can_invite_users": True}                # any admin may send in a group
        try:
            m = await self.hub.tg.call("getChatMember", chat_id=chat, user_id=uid)
            if isinstance(m, dict) and m.get("status") in ("administrator", "creator"):
                return
        except TGError:
            pass
        try:
            await self.hub.tg.call("promoteChatMember", chat_id=chat, user_id=uid, **params)
        except TGError as e:
            log.info("scan account may post: %s", e)
            await self._tell("scanfollow:post", "🧑‍💻 חשבון הסריקה נכנס למחסן, אבל אין לו הרשאה לשלוח בו, ולבוט אין הרשאה לתת לו. "
                                                "צריך להפוך את חשבון הסריקה למנהל במחסן עם הרשאת שליחה.")

    # ------------------------------------------------------------------ after /scanlogin, and the loop
    async def after_login(self, chat: int) -> None:
        try:
            r = await self.in_vault(force=True)
        except Exception as e:  # noqa: BLE001
            log.info("after login: %s", e)
            r = "error"
        try:
            await self.in_places(force=True)                       # 2.50.0: the adult and private groups too
        except Exception as e:  # noqa: BLE001
            log.info("after login places: %s", e)
        waiting = len(await asyncio.to_thread(self.candidates, 500))
        text = {"ok": "📦 חשבון הסריקה כבר נמצא במחסן.", "joined": "📦 חשבון הסריקה נכנס למחסן.",
                "none": "📦 עוד אין מחסן מחובר, אז חשבון הסריקה ייכנס אליו כשיהיה.",
                "nolink": "📦 חשבון הסריקה לא נכנס למחסן: לבוט אין הרשאה להזמין משתמשים לשם.",
                "error": "📦 חשבון הסריקה לא הצליח להיכנס למחסן. אנסה שוב בעוד 10 דקות."}.get(r, "")
        if waiting:
            text += (f"\n👥 {waiting:,} קבוצות וערוצים שנסרקו מחכים לו. הוא ייכנס לאחד כל 10 דקות, עד {self.per_day()} ביום, "
                     "קודם לאלה שיש בהם הכי הרבה קבצים. איפה שצריך אישור הוא שולח בקשה, וכשמאשרים הוא מתחיל להעביר מיד.")
        try:
            await self.hub.tg.send_message(chat, text)
        except Exception:  # noqa: BLE001
            pass

    async def loop(self) -> None:
        await asyncio.sleep(300)
        while True:
            try:
                if self.on() and self.ready():
                    await self.in_vault()
                    try:
                        await self.in_places()                    # 2.50.0
                    except Exception as e:  # noqa: BLE001
                        log.info("scan places: %s", e)
                    await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("scan follow: %s", e)
            await asyncio.sleep(EVERY)

    def lines(self) -> list[str]:
        """For /scanaccount."""
        if not self.ready():
            return []
        c = self.counts()
        t = getattr(self.hub, "vault_posts", None)
        t = t.target("v") if t is not None else None
        vault = "נמצא במחסן ✅" if t and self.db.meta_get("scanfollow:vault", "").startswith(f"{t['chat_id']}:") else "עוד לא נבדק במחסן"
        out = [f"📦 {vault}", f"👥 נמצא ב-{c['in']:,} מתוך {c['sources']:,} הקבוצות והערוצים שנסרקו · היום הצטרף ל-{c['today']} "
                              f"(עד {self.per_day()} ביום)"]
        sg = getattr(self.hub, "scangroups", None)                 # 2.51.2: its own groups are read too
        if sg is not None and sg.line():
            out.append(sg.line())
        if c["requested"]:
            out.append(f"⏳ {c['requested']:,} בקשות הצטרפות מחכות לאישור. כשמאשרים, הוא מתחיל להעביר תוך 2 דקות.")
        if c["links"]:
            out.append(f"🔗 {c['links']:,} קישורים בתור.")
        if c["private"]:
            out.append(f"🔒 {c['private']:,} פרטיים שאין לי דרך להכניס אותו אליהם. שלח קישורי הזמנה: ‎/scanlink ואחריו הקישורים.")
        return out
