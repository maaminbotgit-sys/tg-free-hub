"""content_sources (2.30.0): the admin picks, from a searchable list of his own Telegram groups and channels, where
the bot takes movies from and where it takes songs from.

* The list comes from the admin's own account (the dialogs it is in), kept for 10 minutes.
* 🎬 on: the group's whole history is read (the usual sync job) and its videos join the movie catalog. A group that
  was read before and switched off comes back at once (a full catalog pass), and the sync then adds what is new.
* 🎬 off: the group's videos leave the catalog (its sources are removed; a title left with no source is hidden with
  hidden=2, and comes back by itself when a source returns). The history the bot read stays, so switching on again
  is instant.
* 🎵 on: the group's songs join the music library (the usual import job), and new songs join after every sync.
* 🎵 off: the group stops being a music source; its songs that were never played (never copied to the storage
  channel) leave the library. Songs already in the storage channel stay: they no longer depend on the group.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import features
from .tguser import store as tgstore

log = logging.getLogger("sources")

KEY = "content_sources"
OFF_META = "movie_groups_off"        # groups switched off as movie sources (their history stays)
CACHE_S = 600


class SourcesError(Exception):
    pass


class Sources:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self._dialogs: list[dict] = []
        self._dialogs_at = 0.0
        self._lock = asyncio.Lock()

    @staticmethod
    def enabled() -> bool:
        return features.on(KEY)

    def _need(self) -> None:
        if not self.enabled():
            raise SourcesError("בחירת הקבוצות כבויה כרגע (המתג content_sources).")

    # ------------------------------------------------------------------ movie groups switched off
    def movies_off(self) -> set[int]:
        try:
            return {int(x) for x in json.loads(self.db.meta_get(OFF_META, "[]") or "[]")}
        except (TypeError, ValueError):
            return set()

    def _set_off(self, chat_id: int, off: bool) -> None:
        cur = self.movies_off()
        cur = cur | {int(chat_id)} if off else cur - {int(chat_id)}
        self.db.meta_set(OFF_META, json.dumps(sorted(cur)))

    # ------------------------------------------------------------------ the account's groups
    async def dialogs(self, refresh: bool = False) -> list[dict]:
        tgu = self.hub.tguser
        if not tgu.configured():
            return []
        async with self._lock:
            if refresh or not self._dialogs or time.time() - self._dialogs_at > CACHE_S:
                self._dialogs = await tgu.list_groups(limit=800, scan=3000)
                self._dialogs_at = time.time()
        return self._dialogs

    async def state(self, q: str = "", kind: str = "", refresh: bool = False, lite: bool = False) -> dict:
        """Every group and channel of the account (plus groups read before that are no longer in it), with what it
        feeds. kind: '' | movies | music | groups | channels."""
        self._need()
        tgu = self.hub.tguser
        out = {"configured": tgu.configured(), "error": "", "groups": [],
               "stores": {"movies": bool(self.hub.movies.store()), "music": bool(self.hub.music.store())}}
        dl: list[dict] = []
        if tgu.configured() and not lite:                     # lite: the banner's numbers, without asking Telegram
            try:
                dl = await self.dialogs(refresh)
            except Exception as e:  # noqa: BLE001 - a dropped session or a network error is shown, not raised
                out["error"] = f"לא הצלחתי לקרוא את רשימת הקבוצות מהחשבון: {str(e)[:160]}"
        synced = {g["chat_id"]: g for g in tgstore.groups(self.db)}
        counts = {r["chat_id"]: r["videos"] for r in self.db.q("SELECT chat_id, videos FROM dialog_counts")} if self._has("dialog_counts") else {}
        msongs = self._music_counts()
        mvids = self._movie_counts()
        off = self.movies_off()
        mus = set(self.hub.music.music_groups())
        seen = set()
        rows = []
        for d in dl:
            seen.add(d["id"])
            rows.append(self._row(d["id"], d.get("title", ""), d.get("channel", False), d.get("username", ""), d.get("members"),
                                  synced, counts, msongs, mvids, off, mus, True))
        for cid, g in synced.items():                         # read before, no longer in the dialog list
            if cid not in seen:
                rows.append(self._row(cid, g.get("title", ""), False, g.get("username", ""), None, synced, counts, msongs, mvids,
                                      off, mus, False))
        for cid in mus - seen - set(synced):
            rows.append(self._row(cid, "", False, "", None, synced, counts, msongs, mvids, off, mus, False))
        ql = q.strip().lower().lstrip("@")
        if ql:
            rows = [r for r in rows if ql in (r["title"] or "").lower() or ql in (r["username"] or "").lower() or ql in str(r["id"])]
        if kind == "movies":
            rows = [r for r in rows if r["movies"]]
        elif kind == "music":
            rows = [r for r in rows if r["music"]]
        elif kind == "groups":
            rows = [r for r in rows if not r["channel"]]
        elif kind == "channels":
            rows = [r for r in rows if r["channel"]]
        rows.sort(key=lambda r: (not (r["movies"] or r["music"]), -(r["videos"] or 0), (r["title"] or "").lower()))
        out["groups"] = rows
        out["totals"] = {"all": len(dl), "movies": sum(1 for r in rows if r["movies"]), "music": sum(1 for r in rows if r["music"])}
        return out

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def _music_counts(self) -> dict[int, int]:
        out: dict[int, int] = {}
        for r in self.db.q("SELECT src FROM music_tracks WHERE src LIKE 'grp:%'"):
            try:
                cid = int(r["src"].split(":")[1])
            except (IndexError, ValueError):
                continue
            out[cid] = out.get(cid, 0) + 1
        return out

    def _movie_counts(self) -> dict[int, int]:
        return {r["chat_id"]: r["n"] for r in self.db.q(
            "SELECT chat_id, COUNT(DISTINCT movie_id) n FROM movie_sources WHERE src='grp' GROUP BY chat_id")}

    def _row(self, cid, title, channel, username, members, synced, counts, msongs, mvids, off, mus, member) -> dict:
        g = synced.get(cid)
        return {"id": cid, "title": title or (g or {}).get("title") or str(cid), "channel": bool(channel), "username": username or "",
                "members": members, "member": member, "read": bool(g), "messages": (g or {}).get("total", 0),
                "complete": bool((g or {}).get("complete")), "videos": counts.get(cid), "movies": bool(g) and cid not in off,
                "movie_titles": mvids.get(cid, 0), "music": cid in mus, "songs": msongs.get(cid, 0),
                "busy": self._busy(cid)}

    def _busy(self, cid) -> str:
        jobs = self.hub.jobs
        if jobs.active("sync", str(cid)) or jobs.active("scan", str(cid)):
            return "sync"
        if jobs.active("music", str(cid)):
            return "music"
        return ""

    # ------------------------------------------------------------------ switching
    async def set_movies(self, uid: int, chat_id: int, on: bool, full_history: bool = False) -> dict:
        """full_history: read every message of the group (the old way). By default only its files are read
        (media_scan_default, 2.31.0: Telegram filters them on its side, and several groups are read together)."""
        self._need()
        chat_id = int(chat_id)
        mv = self.hub.movies
        if on:
            was_off = chat_id in self.movies_off()
            self._set_off(chat_id, False)
            read_before = bool(tgstore.group(self.db, chat_id))
            if was_off and read_before:                       # its history is here: the titles come back now
                asyncio.create_task(self._rebuild())
            if features.on("media_scan_default") and not full_history:
                job = self.hub.jobs.start_media_scan(uid, chat_id)
            else:
                job = self.hub.jobs.start_sync(uid, str(chat_id))
            return {"ok": True, "job": job.id, "text": "הקבוצה נוספה. הבוט קורא את הקבצים שלה עכשיו, והסרטים שלה נכנסים לקטלוג בסוף הקריאה."
                    if not read_before else "הקבוצה חזרה לקטלוג. הבוט בודק גם אם נוספו בה סרטונים חדשים."}
        self._set_off(chat_id, True)
        removed = await asyncio.to_thread(self._drop_movies, chat_id)
        mv._home_hit = None                                   # the home screen is built again on the next open
        return {"ok": True, "removed": removed, "text": f"הקבוצה הוסרה מהסרטים. {removed:,} כותרים שהגיעו רק ממנה הוסתרו."}

    async def _rebuild(self) -> None:
        try:
            await self.hub.movies.build_async(full=True)
        except Exception:  # noqa: BLE001
            log.exception("catalog rebuild after a group came back")

    def _drop_movies(self, chat_id: int) -> int:
        db = self.db
        ids = [r["movie_id"] for r in db.q("SELECT DISTINCT movie_id FROM movie_sources WHERE src='grp' AND chat_id=?", (chat_id,))]
        if not ids:
            return 0
        with db._lock:
            db.conn.execute("DELETE FROM movie_sources WHERE src='grp' AND chat_id=?", (chat_id,))
            db.conn.commit()
        gone = 0
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            left = {r["movie_id"] for r in db.q(f"SELECT DISTINCT movie_id FROM movie_sources WHERE movie_id IN ({marks})", tuple(chunk))}
            empty = [m for m in chunk if m not in left]
            if empty:
                em = ",".join("?" * len(empty))
                with db._lock:
                    db.conn.execute(f"UPDATE movies SET n_sources=0, hidden=2 WHERE hidden=0 AND id IN ({em})", tuple(empty))
                    db.conn.execute(f"UPDATE movies SET n_sources=0 WHERE id IN ({em})", tuple(empty))
                    db.conn.commit()
                gone += len(empty)
        self.hub.movies._refresh([m for m in ids])
        db.dirty = True
        return gone

    async def set_music(self, uid: int, chat_id: int, on: bool) -> dict:
        self._need()
        chat_id = int(chat_id)
        ms = self.hub.music
        if on:
            if not ms.store():
                raise SourcesError("קודם צריך ערוץ מחסן לשירים: ⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן.")
            ms.set_music_group(chat_id, True)
            job = self.hub.jobs.start_music_import(uid, chat_id)
            return {"ok": True, "job": job.id, "text": "הקבוצה נוספה למוזיקה. השירים שלה נכנסים לספרייה עכשיו, וגם שירים חדשים אחרי כל סריקה."}
        ms.set_music_group(chat_id, False)
        removed = await asyncio.to_thread(self._drop_songs, chat_id)
        return {"ok": True, "removed": removed,
                "text": f"הקבוצה הוסרה מהמוזיקה. {removed:,} שירים שעוד לא נוגנו הוסרו מהספרייה; שירים שכבר נשמרו בערוץ המחסן נשארים."}

    def _drop_songs(self, chat_id: int) -> int:
        rows = self.db.q("SELECT id FROM music_tracks WHERE src LIKE ? AND file_id=''", (f"grp:{chat_id}:%",))
        for r in rows:
            self.hub.admin.delete_song(r["id"])
        if rows:
            self.db.dirty = True
        return len(rows)
