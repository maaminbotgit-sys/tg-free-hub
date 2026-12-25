"""Wave 7, part A (2.17.0): groups and scans. Every idea is behind its own switch.

group_ranking, group_search_name, group_last_info, scheduled_scan, group_pause, group_priority, group_blacklist,
group_health, group_new_alert, scan_resume, scan_speed_adapt, scan_dry_run, scan_report, channel_forward_rules,
store_health_check
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time

from . import features

on = features.on
log = logging.getLogger("groups")

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_conf(chat_id INTEGER PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0, priority INTEGER NOT NULL DEFAULT 0,
  every TEXT NOT NULL DEFAULT '', next_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS scan_blacklist(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, value INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL, UNIQUE(kind, value));
CREATE TABLE IF NOT EXISTS scan_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, chat_id INTEGER NOT NULL DEFAULT 0,
  title TEXT NOT NULL DEFAULT '', started REAL NOT NULL, ended REAL NOT NULL DEFAULT 0, found INTEGER NOT NULL DEFAULT 0,
  added INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0, reasons TEXT NOT NULL DEFAULT '{}', ok INTEGER NOT NULL DEFAULT 1,
  dry INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS forward_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, target INTEGER NOT NULL,
  kind TEXT NOT NULL DEFAULT 'video', min_mb INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1, hits INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS dialog_counts(chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL, channel INTEGER NOT NULL DEFAULT 0,
  videos INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL);
"""
EVERY = {"hour": 3600, "6h": 6 * 3600, "day": 86400, "week": 7 * 86400}


class GroupsX:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()

    # ================================================================ configuration of a group
    def conf(self, chat_id: int) -> dict:
        r = self.db.one("SELECT * FROM group_conf WHERE chat_id=?", (chat_id,))
        return dict(r) if r else {"chat_id": chat_id, "paused": 0, "priority": 0, "every": "", "next_at": 0}

    def set_conf(self, chat_id: int, **kw) -> dict:
        c = self.conf(chat_id)
        if "paused" in kw:
            if not on("group_pause"):
                raise ValueError("התכונה כבויה כרגע")
            c["paused"] = 1 if kw["paused"] else 0
        if "priority" in kw:
            if not on("group_priority"):
                raise ValueError("התכונה כבויה כרגע")
            c["priority"] = max(-5, min(5, int(kw["priority"])))
        if "every" in kw:
            if not on("scheduled_scan"):
                raise ValueError("התכונה כבויה כרגע")
            if kw["every"] not in ("", *EVERY):
                raise ValueError("תדירות: hour / 6h / day / week")
            c["every"] = kw["every"]
            c["next_at"] = time.time() + EVERY[kw["every"]] if kw["every"] else 0
        self.db.x("INSERT OR REPLACE INTO group_conf(chat_id,paused,priority,every,next_at) VALUES(?,?,?,?,?)",
                  (chat_id, c["paused"], c["priority"], c["every"], c["next_at"]))
        return c

    def paused(self, chat_id: int) -> bool:
        return on("group_pause") and bool(self.conf(chat_id)["paused"])

    def priority(self, chat_id: int) -> int:
        return self.conf(chat_id)["priority"] if on("group_priority") else 0

    # ================================================================ the list in the panel (last info, health, search)
    def groups(self, q: str = "") -> list[dict]:
        from .tguser import store
        out = []
        for g in store.groups(self.db):
            d = dict(g)
            if q and on("group_search_name") and q.lower() not in (d.get("title") or "").lower() and q not in str(d["chat_id"]):
                continue
            d.update({k: v for k, v in self.conf(d["chat_id"]).items() if k != "chat_id"})
            if on("group_last_info"):
                r = self.db.one("SELECT MAX(ts) t FROM tg_messages WHERE chat_id=? AND kind='video'", (d["chat_id"],))
                d["last_video_at"] = r["t"] or 0
                d["scanned_at"] = d.get("synced_at", 0)
            if on("group_health"):
                d["health"] = self.health(d["chat_id"])
            out.append(d)
        if on("group_priority"):
            out.sort(key=lambda g: -g.get("priority", 0))
        return out

    def health(self, chat_id: int) -> dict:
        """group_health: broken files (user reports) and file names that did not become a title, in %."""
        n = self.db.one("SELECT COUNT(*) c FROM movie_sources WHERE chat_id=? AND src='grp'", (chat_id,))["c"]
        broken = 0
        if self.db.one("SELECT 1 FROM sqlite_master WHERE name='broken_reports'"):
            broken = self.db.one("SELECT COUNT(DISTINCT b.source_id) c FROM broken_reports b JOIN movie_sources s ON s.id=b.source_id "
                                 "WHERE s.chat_id=?", (chat_id,))["c"]
        files = self.db.one("SELECT COUNT(*) c FROM tg_messages WHERE chat_id=? AND kind='video'", (chat_id,))["c"]
        files += self.db.one("SELECT COUNT(*) c FROM src_keep WHERE chat_id=?", (chat_id,))["c"]     # 2.41.0: placed files
        unparsed = max(files - n, 0)
        return {"files": files, "titles_sources": n, "broken": broken, "broken_pct": round(100 * broken / n, 1) if n else 0,
                "unparsed": unparsed, "unparsed_pct": round(100 * unparsed / files, 1) if files else 0}

    # ================================================================ group_ranking + group_new_alert
    async def ranking(self, refresh: bool = False, limit: int = 80) -> list[dict]:
        """Every group / channel of the account with its number of videos (one count request each, no reading)."""
        if not on("group_ranking"):
            raise ValueError("התכונה כבויה כרגע")
        fresh = self.db.one("SELECT MIN(ts) t FROM dialog_counts")
        if refresh or not fresh or not fresh["t"] or time.time() - fresh["t"] > 6 * 3600:
            await self.count_dialogs(limit)
        scanned = {g["chat_id"] for g in self.db.q("SELECT chat_id FROM tg_groups")}
        return [dict(r, scanned=r["chat_id"] in scanned, **{k: v for k, v in self.conf(r["chat_id"]).items() if k in ("paused", "priority")})
                for r in self.db.q("SELECT * FROM dialog_counts ORDER BY videos DESC LIMIT ?", (limit,))]

    async def count_dialogs(self, limit: int = 80) -> int:
        tgu = self.hub.tguser
        gl = await tgu.list_groups(limit)
        known = {r["chat_id"] for r in self.db.q("SELECT chat_id FROM dialog_counts")}
        new = [g for g in gl if g["id"] not in known]
        c = await tgu.client()
        try:
            from telethon.tl.types import InputMessagesFilterVideo
            flt = InputMessagesFilterVideo()
        except ImportError:
            flt = None
        for g in gl:
            videos = 0
            try:
                res = await c.get_messages(g["id"], limit=0, filter=flt)
                videos = int(getattr(res, "total", 0) or 0)
            except Exception as e:  # noqa: BLE001
                from .tguser.history import flood_seconds
                w = flood_seconds(e)
                if w:
                    await asyncio.sleep(min(w, 30) + 1)
            self.db.x("INSERT OR REPLACE INTO dialog_counts(chat_id,title,channel,videos,ts) VALUES(?,?,?,?,?)",
                      (g["id"], g["title"], 1 if g.get("channel") else 0, videos, time.time()), mark_dirty=False)
            await asyncio.sleep(0.3)
        if known and new and on("group_new_alert"):
            await self.hub.notify_admins("🆕 החשבון שלך הצטרף לקבוצות חדשות:\n" + "\n".join(f"• {g['title']}" for g in new[:15]))
        return len(gl)

    # ================================================================ group_blacklist
    def block(self, kind: str, value: int, note: str = "") -> int:
        if not on("group_blacklist"):
            raise ValueError("התכונה כבויה כרגע")
        if kind not in ("chat", "sender"):
            raise ValueError("סוג: chat או sender")
        return self.db.x("INSERT OR IGNORE INTO scan_blacklist(kind,value,note,ts) VALUES(?,?,?,?)", (kind, int(value), note[:80], time.time()))

    def unblock(self, bid: int) -> None:
        self.db.x("DELETE FROM scan_blacklist WHERE id=?", (bid,))

    def blacklist(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM scan_blacklist ORDER BY ts DESC")]

    def blocked_sets(self) -> tuple[set, set]:
        if not on("group_blacklist"):
            return set(), set()
        chats, senders = set(), set()
        for r in self.db.q("SELECT kind, value FROM scan_blacklist"):
            (chats if r["kind"] == "chat" else senders).add(r["value"])
        return chats, senders

    # ================================================================ scan_report / scan history
    def run_start(self, kind: str, chat_id: int = 0, title: str = "", dry: bool = False) -> int:
        return self.db.x("INSERT INTO scan_runs(kind,chat_id,title,started,dry) VALUES(?,?,?,?,?)", (kind, chat_id, title, time.time(), 1 if dry else 0),
                         mark_dirty=False)

    def run_end(self, rid: int, found: int = 0, added: int = 0, rejected: int = 0, reasons: dict | None = None, error: str = "") -> None:
        self.db.x("UPDATE scan_runs SET ended=?, found=?, added=?, rejected=?, reasons=?, ok=?, error=? WHERE id=?",
                  (time.time(), found, added, rejected, json.dumps(reasons or {}, ensure_ascii=False), 0 if error else 1, error[:300], rid),
                  mark_dirty=False)

    def runs(self, limit: int = 50) -> list[dict]:
        return [dict(r, reasons=json.loads(r["reasons"] or "{}")) for r in self.db.q("SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (limit,))]

    def report_text(self, run: dict) -> str:
        rs = run.get("reasons") or {}
        lines = [f"נמצאו {run['found']:,} · נוספו {run['added']:,} · נדחו {run['rejected']:,}"]
        lines += [f"  {k}: {v:,}" for k, v in sorted(rs.items(), key=lambda x: -x[1])[:8]]
        return "\n".join(lines)

    # ================================================================ scan_dry_run
    async def dry_run(self, ref) -> dict:
        """How many new messages and videos a scan would bring, without writing anything."""
        if not on("scan_dry_run"):
            raise ValueError("התכונה כבויה כרגע")
        tgu = self.hub.tguser
        ent, chat_id, title = await tgu.resolve(ref)
        from .tguser import store
        start = store.last_id(self.db, chat_id) if on("scan_resume") else 0
        c = await tgu.client()
        rid = self.run_start("dry", chat_id, title, dry=True)
        try:
            from telethon.tl.types import InputMessagesFilterVideo
            flt = InputMessagesFilterVideo()
        except ImportError:
            flt = None
        try:
            allm = await c.get_messages(ent, limit=0, min_id=start)
            vids = await c.get_messages(ent, limit=0, min_id=start, filter=flt)
            n_all, n_vid = int(getattr(allm, "total", 0) or 0), int(getattr(vids, "total", 0) or 0)
        except Exception as e:  # noqa: BLE001
            self.run_end(rid, error=str(e))
            raise ValueError(f"הספירה נכשלה: {type(e).__name__}") from None
        self.run_end(rid, found=n_vid, reasons={"הודעות חדשות": n_all, "סרטונים חדשים": n_vid})
        return {"chat_id": chat_id, "title": title, "messages": n_all, "videos": n_vid, "from_id": start}

    # ================================================================ channel_forward_rules
    def add_rule(self, chat_id: int, target: int, min_mb: int = 0) -> int:
        if not on("channel_forward_rules"):
            raise ValueError("התכונה כבויה כרגע")
        return self.db.x("INSERT INTO forward_rules(chat_id,target,min_mb) VALUES(?,?,?)", (chat_id, target, max(0, min_mb)))

    def rules(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM forward_rules ORDER BY id")]

    def del_rule(self, rid: int) -> None:
        self.db.x("DELETE FROM forward_rules WHERE id=?", (rid,))

    async def on_new_message(self, chat_id: int, message, msg) -> int:
        """the live listener: a new video in a group with a rule is forwarded (by your account) to the storage channel."""
        if not on("channel_forward_rules") or msg.kind != "video":
            return 0
        n = 0
        for r in self.db.q("SELECT * FROM forward_rules WHERE chat_id=? AND enabled=1", (chat_id,)):
            if r["min_mb"] and (msg.size or 0) < r["min_mb"] * 2**20:
                continue
            if chat_id in self.blocked_sets()[0] or (msg.sender_id and msg.sender_id in self.blocked_sets()[1]):
                continue
            try:
                c = await self.hub.tguser.client()
                await c.forward_messages(r["target"], message)
                self.db.x("UPDATE forward_rules SET hits=hits+1 WHERE id=?", (r["id"],), mark_dirty=False)
                n += 1
            except Exception as e:  # noqa: BLE001
                log.warning("forward rule %s failed: %s", r["id"], e)
        return n

    # ================================================================ store_health_check
    async def store_health(self, sample: int = 40) -> dict:
        """a sample of the files in the storage channels: which ones were deleted (read with your account)."""
        if not on("store_health_check"):
            raise ValueError("התכונה כבויה כרגע")
        c = await self.hub.tguser.client()
        out = {}
        stores = []
        ms = self.hub.movies.store()
        if ms:
            stores.append(("movies", int(ms["id"]), [r["msg_id"] for r in self.db.q(
                "SELECT msg_id FROM movie_sources WHERE src='lib' AND chat_id=? ORDER BY RANDOM() LIMIT ?", (int(ms["id"]), sample))]))
        mu = self.hub.music.store()
        if mu:
            stores.append(("music", int(mu["id"]), [r["message_id"] for r in self.db.q(
                "SELECT message_id FROM music_tracks WHERE status='ready' AND chat_id=? ORDER BY RANDOM() LIMIT ?", (int(mu["id"]), sample))]))
        for name, chat, ids in stores:
            if not chat or not ids:
                continue
            try:
                got = await c.get_messages(chat, ids=ids)
                missing = [i for i, m in zip(ids, got) if m is None]
            except Exception as e:  # noqa: BLE001
                out[name] = {"error": f"{type(e).__name__}"}
                continue
            out[name] = {"checked": len(ids), "missing": len(missing), "missing_ids": missing[:30]}
        self.db.meta_set("store_health", json.dumps({"ts": time.time(), **out}))
        return out

    # ================================================================ scheduled_scan (the loop)
    async def due_scans(self) -> int:
        if not on("scheduled_scan") or not self.hub.tguser.configured():
            return 0
        now = time.time()
        rows = self.db.q("SELECT * FROM group_conf WHERE every!='' AND next_at<=? ORDER BY priority DESC", (now,))
        n = 0
        admin = sorted(self.hub.s.admin_ids)[0] if self.hub.s.admin_ids else 0
        for r in rows:
            self.db.x("UPDATE group_conf SET next_at=? WHERE chat_id=?", (now + EVERY.get(r["every"], 86400), r["chat_id"]))
            if self.paused(r["chat_id"]) or not admin:
                continue
            try:
                self.hub.jobs.start_sync(admin, str(r["chat_id"]))
                n += 1
            except Exception as e:  # noqa: BLE001
                log.warning("scheduled scan %s: %s", r["chat_id"], e)
        return n

    async def loop(self) -> None:
        await asyncio.sleep(120 + random.random() * 30)
        while True:
            try:
                await self.due_scans()
                if on("group_new_alert") and self.hub.tguser.configured():
                    last = float(self.db.meta_get("groups:new_check", "0") or 0)
                    if time.time() - last > 6 * 3600:
                        self.db.meta_set("groups:new_check", str(time.time()))
                        await self.count_dialogs()
            except Exception as e:  # noqa: BLE001
                log.warning("groups loop: %s", e)
            await asyncio.sleep(300)
