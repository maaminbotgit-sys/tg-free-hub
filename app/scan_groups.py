"""2.51.2 scan_own_groups: the groups and channels the scan account itself is a member of are scanned for movies too.

Until now the groups that were read were the ones the personal account scanned (and the ones added by hand). The scan
account is often in other groups as well. Every 6 hours the bot reads the scan account's list of groups and channels;
every one that was never read is read by the scan account (its whole history, like any group sync, in 📋 המשימות שלי),
its videos go into the catalog, and from then on it is kept up to date like the others.

Left out: the storage places themselves (main, private, adult, genres, the storage channel), groups on the blacklist,
groups switched off as movie sources, and private chats. At most 10 new groups start a round, one is read at a time
(the sync queue), so the account is never asked for much at once.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("hub.scangroups")

KEY = "scan_own_groups"
EVERY = 6 * 3600
PER_ROUND = 10
SCAN_DIALOGS = 3000


class ScanGroups:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep
        self.last: dict = {}

    @staticmethod
    def on() -> bool:
        return features.on(KEY) and features.on("scan_account")

    def su(self):
        g2 = getattr(self.hub, "g2", None)
        return getattr(g2, "scan_user", None) if g2 is not None else None

    def ready(self) -> bool:
        su = self.su()
        return self.on() and su is not None and su.configured()

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def skip(self) -> set[int]:
        """Chats that are never read this way."""
        out: set[int] = set()
        posts = getattr(self.hub, "vault_posts", None)
        if posts is not None:
            try:
                out |= {int(t["chat_id"]) for t in posts.targets()}
            except Exception:  # noqa: BLE001
                pass
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            out.add(int(v.chat_id()))
        gx = getattr(self.hub, "groups", None)
        if gx is not None:
            out |= set(gx.blocked_sets()[0])
        src = getattr(self.hub, "sources", None)
        if src is not None:
            try:
                out |= set(src.movies_off())
            except Exception:  # noqa: BLE001
                pass
        return out

    def known(self) -> set[int]:
        return {int(r["chat_id"]) for r in self.db.q("SELECT chat_id FROM tg_groups")} if self._has("tg_groups") else set()

    async def new_groups(self) -> list[dict]:
        """The scan account's groups and channels that were never read."""
        su = self.su()
        dl = await su.list_groups(limit=SCAN_DIALOGS, scan=SCAN_DIALOGS)
        skip, known = self.skip(), self.known()
        out = [d for d in dl if int(d["id"]) < 0 and int(d["id"]) not in skip and int(d["id"]) not in known]
        self.last = {"groups": len(dl), "new": len(out), "at": time.time()}
        self.db.meta_set("scangroups:last", f"{len(dl)}:{len(out)}:{int(time.time())}")
        return out

    def _admin(self) -> int:
        ids = sorted(self.hub.s.admin_ids) if getattr(self.hub.s, "admin_ids", None) else []
        return ids[0] if ids else 0

    async def round(self) -> int:
        """-> how many groups started to be read now."""
        if not self.ready():
            return 0
        jobs = getattr(self.hub, "jobs", None)
        admin = self._admin()
        if jobs is None or not admin:
            return 0
        n = 0
        for d in await self.new_groups():
            if n >= PER_ROUND:
                break
            chat = int(d["id"])
            if self.db.meta_get(f"scangroups:started:{chat}", ""):
                continue                                     # started before (and still waiting or failed): not again
            try:
                jobs.start_sync(admin, str(chat), via="scan")
            except Exception as e:  # noqa: BLE001
                log.info("scan own group %s: %s", chat, e)
                continue
            self.db.meta_set(f"scangroups:started:{chat}", str(int(time.time())))
            n += 1
        if n:
            self.db.meta_set("scangroups:total", str(int(self.db.meta_get("scangroups:total", "0") or 0) + n))
        return n

    async def loop(self) -> None:
        await self.sleep(180)
        while True:
            try:
                await self.round()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("scan own groups: %s", e)
            await self.sleep(EVERY)

    def line(self) -> str:
        if not self.ready():
            return ""
        v = (self.db.meta_get("scangroups:last", "") or "").split(":")
        total = int(self.db.meta_get("scangroups:total", "0") or 0)
        if len(v) < 2:
            return "👥 קבוצות של חשבון הסריקה: נבדק בקרוב"
        return (f"👥 חשבון הסריקה חבר ב-{int(v[0]):,} קבוצות וערוצים · {int(v[1]):,} עוד לא נקראו · "
                f"נכנסו לסריקה עד עכשיו: {total:,} (עד {PER_ROUND} בכל 6 שעות)")
