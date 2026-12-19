"""Wave 7, parts C + D (2.19.0): more admin tools and statistics. Every idea is behind its own switch.

C, the panel:   admin_home_cards, admin_todo_queue, admin_user_lookup, admin_user_card, admin_user_notes, admin_user_tags,
                admin_quick_actions, admin_id_search, saved_filters, review_mark_seen
C, messages:    targeted_broadcast, scheduled_broadcast, broadcast_drafts, broadcast_preview, broadcast_progress, purge_blocked_users,
                release_notes_admin, new_user_template
C, operations:  jobs_board, scan_history, catalog_diff, bulk_edit, bulk_find_replace, link_health_scan, log_download,
                view_as_user, time_based_access, demo_mode
D, statistics:  top_watched, peak_hours, retention_chart, join_source, top_searches, wanted_no_file, send_success_rate,
                cost_per_user, weekly_trends, monthly_report_export
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import time
from datetime import datetime, timedelta

from . import features

on = features.on
log = logging.getLogger("hub.adminmore")

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_tags(user_id INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(user_id, tag));
CREATE INDEX IF NOT EXISTS idx_user_tags ON user_tags(tag);
CREATE TABLE IF NOT EXISTS saved_filters(id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, name TEXT NOT NULL, params TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS review_seen(kind TEXT NOT NULL, ref TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(kind, ref));
CREATE TABLE IF NOT EXISTS catalog_diffs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, added TEXT NOT NULL, removed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS release_notes(id INTEGER PRIMARY KEY AUTOINCREMENT, version TEXT NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS feature_windows(feature TEXT PRIMARY KEY, days TEXT NOT NULL DEFAULT '0123456', start INTEGER NOT NULL DEFAULT 0,
  end INTEGER NOT NULL DEFAULT 1440);
CREATE TABLE IF NOT EXISTS send_stats(id INTEGER PRIMARY KEY AUTOINCREMENT, ok INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '', ts REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_send_stats ON send_stats(ts);
"""

TODO_KINDS = {"request": "🙋 בקשה", "broken": "🛠 קובץ שבור", "genre": "🏷️ ז'אנר מנוחש", "feedback": "💬 משוב", "ticket": "🎫 פנייה",
              "comment": "🚩 תגובה שדווחה", "failed_song": "❌ שיר שנכשל"}
DEMO = [("החלום הכחול", 2021), ("עיר של אור", 2019), ("הדרך הארוכה", 2022), ("סוד בים", 2018), ("לילה אחרון", 2023),
        ("חברים לנצח", 2020), ("המסע לצפון", 2017), ("בית על הגבעה", 2024), ("השעון העתיק", 2016), ("קיץ אחד", 2021),
        ("הכוכב הנופל", 2019), ("שקט בעמק", 2022)]
SEND_REASONS = {"blocked": "המשתמש חסם את הבוט", "deleted": "הקובץ נמחק מהקבוצה", "big": "קובץ גדול מדי", "flood": "טלגרם האטה",
                "network": "תקלת רשת", "other": "אחר"}
QUICK = {"catalog": "🔄 עדכון הקטלוג", "scan_all": "📥 סריקת כל הקבוצות", "backup": "💾 גיבוי עכשיו", "cache": "🧹 ניקוי מטמון",
         "maintain": "🩺 תחזוקת מסד הנתונים"}


def day_start(ts: float) -> float:
    d = datetime.fromtimestamp(ts)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class AdminMore:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            c = self.db.conn
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
            for col, ddl in (("inactive", "INTEGER NOT NULL DEFAULT 0"), ("source", "TEXT NOT NULL DEFAULT ''")):
                if have and col not in have:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            c.commit()
        self.link_task: asyncio.Task | None = None
        self.purge_task: asyncio.Task | None = None

    # ================================================================ helpers
    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE name=?", (t,)))

    def _q(self, sql: str, args=()) -> list[dict]:
        return [dict(r) for r in self.db.q(sql, args)]

    def name(self, uid: int) -> str:
        return self.hub.community.display(uid)

    def active_users_where(self) -> str:
        """purge_blocked_users: who blocked the bot leaves the statistics."""
        return "COALESCE(inactive,0)=0" if on("purge_blocked_users") else "1"

    # ================================================================ admin_home_cards, admin_todo_queue
    def todo(self, limit: int = 80) -> list[dict]:
        seen = {(r["kind"], r["ref"]) for r in self.db.q("SELECT kind, ref FROM review_seen")}
        out: list[dict] = []

        def add(kind, ref, title, sub="", ts=0.0, link=""):
            if (kind, str(ref)) not in seen:
                out.append({"kind": kind, "label": TODO_KINDS[kind], "ref": str(ref), "title": title, "sub": sub, "ts": ts, "link": link})
        if self._has("movie_requests"):
            for r in self.db.q("SELECT id, query, user_id, ts FROM movie_requests WHERE status='open' ORDER BY ts DESC LIMIT 40"):
                add("request", r["id"], r["query"], self.name(r["user_id"]), r["ts"])
        if self._has("broken_reports"):
            for r in self.db.q("SELECT b.id, b.movie_id, b.note, b.ts, m.title FROM broken_reports b LEFT JOIN movies m ON m.id=b.movie_id "
                               "WHERE b.status='open' ORDER BY b.ts DESC LIMIT 40"):
                add("broken", r["id"], r["title"] or f"#{r['movie_id']}", r["note"], r["ts"], f"movies.html#m={r['movie_id']}")
        if self._has("genre_meta"):
            for r in self.db.q("SELECT m.id, m.title, m.added FROM genre_meta g JOIN movies m ON m.id=g.movie_id WHERE g.src IN ('caption','ai') "
                               "AND COALESCE(g.confirmed,0)=0 AND m.hidden=0 AND rvis(m.id) ORDER BY m.added DESC LIMIT 30"):
                add("genre", r["id"], r["title"], "", r["added"], f"movies.html#m={r['id']}")
        if self._has("feedback"):
            for r in self.db.q("SELECT id, text, user_id, ts FROM feedback WHERE status='new' ORDER BY ts DESC LIMIT 30"):
                add("feedback", r["id"], r["text"][:120], self.name(r["user_id"]) if r["user_id"] else "אנונימי", r["ts"])
        if self._has("tickets"):
            for r in self.db.q("SELECT id, subject, user_id, ts FROM tickets WHERE status='open' ORDER BY ts DESC LIMIT 30"):
                add("ticket", r["id"], r["subject"], self.name(r["user_id"]), r["ts"])
        if self._has("movie_comments"):
            for r in self.db.q("SELECT id, text, movie_id, ts FROM movie_comments WHERE reports>0 AND hidden=0 ORDER BY ts DESC LIMIT 20"):
                add("comment", r["id"], r["text"][:120], "", r["ts"], f"movies.html#m={r['movie_id']}")
        for r in self.db.q("SELECT id, title, artist, added, error FROM music_tracks WHERE status='failed' ORDER BY added DESC LIMIT 20"):
            add("failed_song", r["id"], f"{r['title']} · {r['artist']}", r["error"][:80], r["added"])
        out.sort(key=lambda x: -(x["ts"] or 0))
        return out[:limit]

    def todo_done(self, kind: str, ref: str) -> None:
        if kind not in TODO_KINDS and kind not in ("no_poster", "guessed", "suspicious"):
            raise ValueError("סוג לא מוכר")
        self.db.x("INSERT OR REPLACE INTO review_seen(kind,ref,ts) VALUES(?,?,?)", (kind, str(ref)[:60], time.time()))

    def review_unseen(self, review: dict) -> dict:
        """review_mark_seen: rows that were already checked are not shown again."""
        seen = {(r["kind"], r["ref"]) for r in self.db.q("SELECT kind, ref FROM review_seen")}
        return {k: [m for m in v if (k, str(m["id"])) not in seen] for k, v in review.items()}

    def home(self) -> list[dict]:
        now = time.time()
        cards = []
        errs = len([t for t in getattr(self.hub.community, "_errors", []) if now - t < 3600])
        cards.append({"key": "errors", "icon": "🚨", "title": "שגיאות בשעה האחרונה", "value": errs, "level": "bad" if errs >= 5 else "warn" if errs else "ok",
                      "go": "system"})
        todo = self.todo(500)
        cards.append({"key": "todo", "icon": "📝", "title": "ממתין לבדיקה", "value": len(todo), "level": "warn" if todo else "ok", "go": "todo"})
        new = self.db.one("SELECT COUNT(*) c FROM users WHERE first_seen>?", (day_start(now),))["c"]
        cards.append({"key": "new_users", "icon": "👋", "title": "משתמשים חדשים היום", "value": new, "level": "ok", "go": "users"})
        jobs = [j for j in self.hub.jobs.items.values() if j.active] if getattr(self.hub, "jobs", None) else []
        cards.append({"key": "jobs", "icon": "⚙️", "title": "משימות רצות", "value": len(jobs), "level": "ok", "go": "jobs"})
        broken = self.db.one("SELECT COUNT(*) c FROM broken_reports WHERE status='open'")["c"] if self._has("broken_reports") else 0
        cards.append({"key": "broken", "icon": "🛠", "title": "קבצים שדווחו כשבורים", "value": broken, "level": "warn" if broken else "ok", "go": "todo"})
        added = self.db.one("SELECT COUNT(*) c FROM movies WHERE added>? AND hidden=0 AND rvis(id)", (now - 86400,))["c"]
        cards.append({"key": "added", "icon": "🎬", "title": "כותרים חדשים ב-24 שעות", "value": added, "level": "ok", "go": "content"})
        try:
            over = self.hub.admin.over_budget()
        except Exception:  # noqa: BLE001
            over = False
        if over:
            cards.append({"key": "budget", "icon": "💸", "title": "תקציב ה-AI נגמר", "value": "⛔", "level": "bad", "go": "reports"})
        return cards

    # ================================================================ admin_user_tags, admin_user_card
    def tags(self, uid: int) -> list[str]:
        return [r["tag"] for r in self.db.q("SELECT tag FROM user_tags WHERE user_id=? ORDER BY tag", (uid,))]

    def all_tags(self) -> list[dict]:
        return self._q("SELECT tag, COUNT(*) n FROM user_tags GROUP BY tag ORDER BY n DESC")

    def set_tags(self, uid: int, tags: list[str]) -> list[str]:
        clean = sorted({re.sub(r"[\s,]+", "_", t.strip())[:24] for t in tags if t.strip()})[:12]
        with self.db._lock:
            self.db.conn.execute("DELETE FROM user_tags WHERE user_id=?", (uid,))
            self.db.conn.executemany("INSERT OR IGNORE INTO user_tags(user_id,tag) VALUES(?,?)", [(uid, t) for t in clean])
            self.db.conn.commit()
        return clean

    def history(self, uid: int) -> dict:
        out: dict = {}
        if self._has("sent_log"):
            out["titles"] = self._q("SELECT s.movie_id id, m.title, s.season, s.episode, s.ts FROM sent_log s JOIN movies m ON m.id=s.movie_id "
                                    "WHERE s.user_id=? ORDER BY s.ts DESC LIMIT 15", (uid,))
        if self._has("music_plays"):
            out["songs"] = self._q("SELECT t.id, t.title, t.artist, p.ts FROM music_plays p JOIN music_tracks t ON t.id=p.track_id "
                                   "WHERE p.user_id=? ORDER BY p.ts DESC LIMIT 15", (uid,))
        if self._has("search_log"):
            out["searches"] = self._q("SELECT q, n, ts FROM search_log WHERE user_id=? ORDER BY ts DESC LIMIT 15", (uid,))
        if self._has("movie_requests"):
            out["requests"] = self._q("SELECT query, status, ts FROM movie_requests WHERE user_id=? ORDER BY ts DESC LIMIT 10", (uid,))
        u = self.db.one("SELECT * FROM users WHERE id=?", (uid,))
        if u and "source" in u.keys():
            out["source"] = self.source_label(u["source"], u["ref_by"])
        return out

    # ================================================================ saved_filters
    def filters(self, scope: str) -> list[dict]:
        return [dict(r, params=json.loads(r["params"])) for r in self.db.q("SELECT * FROM saved_filters WHERE scope=? ORDER BY name", (scope,))]

    def save_filter(self, scope: str, name: str, params: dict) -> int:
        if not name.strip():
            raise ValueError("צריך שם")
        if scope not in ("users", "catalog", "songs", "log"):
            raise ValueError("לא מוכר")
        return self.db.x("INSERT INTO saved_filters(scope,name,params,ts) VALUES(?,?,?,?)",
                         (scope, name.strip()[:40], json.dumps(params, ensure_ascii=False)[:1000], time.time()))

    def del_filter(self, fid: int) -> None:
        self.db.x("DELETE FROM saved_filters WHERE id=?", (fid,))

    # ================================================================ broadcasts: targeted, scheduled, drafts, preview
    TARGETS = {"all": "כל המשתמשים", "admins": "רק מנהלים (בדיקה)", "active7": "פעילים השבוע", "active30": "פעילים החודש",
               "new7": "הצטרפו השבוע", "idle30": "לא היו חודש"}

    def check_target(self, target: str) -> str:
        target = (target or "all").strip()
        if target in ("all", "admins"):
            return target
        if not on("targeted_broadcast"):
            raise ValueError("שליחה ממוקדת כבויה")
        if target in self.TARGETS or target.isdigit() or (target.startswith("tag:") and len(target) > 4):
            return target
        raise ValueError("קהל לא מוכר")

    def targets(self, target: str) -> list[int]:
        now = time.time()
        if target == "new7":
            return [r["id"] for r in self.db.q("SELECT id FROM users WHERE first_seen>? AND COALESCE(inactive,0)=0", (now - 7 * 86400,))]
        if target == "idle30":
            return [r["id"] for r in self.db.q("SELECT id FROM users WHERE last_seen<? AND COALESCE(inactive,0)=0", (now - 30 * 86400,))]
        return []

    def schedule(self, bid: int, at: float) -> None:
        if not on("scheduled_broadcast"):
            raise ValueError("תזמון כבוי")
        if at < time.time() + 30:
            raise ValueError("הזמן כבר עבר")
        self.db.x("UPDATE broadcasts SET status='scheduled', at=? WHERE id=? AND status IN ('draft','scheduled')", (at, bid))

    def drafts(self) -> list[dict]:
        return self._q("SELECT * FROM broadcasts WHERE status IN ('draft','scheduled') ORDER BY id DESC LIMIT 30")

    def edit_draft(self, bid: int, text: str, target: str) -> None:
        text = text.strip()[:3500]
        if not text:
            raise ValueError("ההודעה ריקה")
        self.db.x("UPDATE broadcasts SET text=?, target=? WHERE id=? AND status IN ('draft','scheduled')", (text, self.check_target(target), bid))

    def del_draft(self, bid: int) -> None:
        self.db.x("DELETE FROM broadcasts WHERE id=? AND status IN ('draft','scheduled')", (bid,))

    async def preview(self, uid: int, text: str) -> None:
        if not text.strip():
            raise ValueError("ההודעה ריקה")
        await self.hub.tg.send_message(uid, "👁 תצוגה מקדימה (רק אתה רואה):\n\n" + text.strip()[:3500])

    async def due_broadcasts(self) -> int:
        n = 0
        if not on("scheduled_broadcast"):
            return 0
        for r in self.db.q("SELECT id FROM broadcasts WHERE status='scheduled' AND at>0 AND at<=?", (time.time(),)):
            self.db.x("UPDATE broadcasts SET status='draft' WHERE id=?", (r["id"],))
            self.hub.admin.bc_start(r["id"])
            n += 1
        return n

    # ================================================================ purge_blocked_users
    def inactive_count(self) -> int:
        return self.db.one("SELECT COUNT(*) c FROM users WHERE COALESCE(inactive,0)=1")["c"]

    async def find_blocked(self, limit: int = 2000) -> dict:
        """Asks Telegram quietly (a 'typing…' action) who still has the bot; who blocked it is marked inactive."""
        from .telegram import TGError
        checked = blocked = 0
        rows = self.db.q("SELECT id FROM users WHERE COALESCE(inactive,0)=0 ORDER BY last_seen LIMIT ?", (limit,))
        admins = set(self.hub.s.admin_ids)
        for r in rows:
            if r["id"] in admins:
                continue
            try:
                await self.hub.tg.call("sendChatAction", chat_id=r["id"], action="typing")
            except TGError as e:
                d = (e.description or "").lower()
                if e.code == 403 or "blocked" in d or "deactivated" in d or "not found" in d:
                    self.hub.admin.mark_inactive(r["id"])
                    blocked += 1
            except Exception:  # noqa: BLE001
                pass
            checked += 1
            await asyncio.sleep(0.06)
        self.db.meta_set("purge:last", json.dumps({"ts": time.time(), "checked": checked, "blocked": blocked}))
        return {"checked": checked, "blocked": blocked}

    def reactivate(self, uid: int) -> None:
        """A user who writes again is back in the statistics."""
        self.db.x("UPDATE users SET inactive=0 WHERE id=? AND COALESCE(inactive,0)=1", (uid,), mark_dirty=False)

    # ================================================================ jobs_board, scan_history
    def jobs(self) -> list[dict]:
        J = getattr(self.hub, "jobs", None)
        if not J:
            return []
        out = []
        for j in sorted(J.items.values(), key=lambda j: -j.id)[:40]:
            d = j.public()
            d.update(user=self.name(j.user_id), user_id=j.user_id, name=j.name(), elapsed=int(j.elapsed()), eta=j.eta(), result=(j.result or "")[:400])
            out.append(d)
        return out

    def cancel_job(self, jid: int) -> bool:
        j = self.hub.jobs.items.get(jid)
        if not j or not j.active:
            return False
        if j.task:
            j.task.cancel()
        else:
            j.status = "cancelled"
        return True

    def scans(self, limit: int = 100) -> list[dict]:
        if not self._has("scan_runs"):
            return []
        return [dict(r, reasons=json.loads(r["reasons"] or "{}")) for r in self.db.q("SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (limit,))]

    # ================================================================ catalog_diff
    def visible_ids(self) -> set[int]:
        return {r["id"] for r in self.db.q("SELECT id FROM movies WHERE hidden=0 AND rvis(id)")}

    def record_diff(self, before: set[int], after: set[int]) -> None:
        added, removed = sorted(after - before), sorted(before - after)
        if not added and not removed:
            return
        self.db.x("INSERT INTO catalog_diffs(ts,added,removed) VALUES(?,?,?)", (time.time(), json.dumps(added[:3000]), json.dumps(removed[:3000])),
                  mark_dirty=False)
        self.db.x("DELETE FROM catalog_diffs WHERE id NOT IN (SELECT id FROM catalog_diffs ORDER BY id DESC LIMIT 60)", mark_dirty=False)

    def diffs(self, limit: int = 20) -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM catalog_diffs ORDER BY id DESC LIMIT ?", (limit,)):
            a, rm = json.loads(r["added"]), json.loads(r["removed"])
            names = {x["id"]: x["title"] for x in self.db.q(f"SELECT id, title FROM movies WHERE id IN ({','.join('?' * len(a[:30] + rm[:30])) or 'NULL'})",
                                                              tuple(a[:30] + rm[:30]))} if (a or rm) else {}
            out.append({"id": r["id"], "ts": r["ts"], "added_n": len(a), "removed_n": len(rm),
                        "added": [{"id": i, "title": names.get(i, f"#{i}")} for i in a[:30]],
                        "removed": [{"id": i, "title": names.get(i, f"#{i} (נמחק)")} for i in rm[:30]]})
        return out

    # ================================================================ bulk_edit, bulk_find_replace
    def bulk(self, ids: list[int], action: str, value=None, by: int = 0) -> int:
        ids = [int(i) for i in ids][:500]
        if not ids:
            raise ValueError("לא נבחרו כותרים")
        adm = self.hub.movies.admin
        n = 0
        for mid in ids:
            try:
                if action in ("hide", "unhide"):
                    if adm.edit(mid, {"hidden": action == "hide"}, by):
                        n += 1
                elif action in ("genre_add", "genre_del"):
                    cur = [r["genre"] for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,))]
                    g = int(value)
                    new = (cur + [g]) if action == "genre_add" and g not in cur else [x for x in cur if x != g] if action == "genre_del" else cur
                    if new != cur:
                        adm.set_genres(mid, new, by)
                        n += 1
                elif action == "type":
                    if adm.edit(mid, {"type": value}, by):
                        n += 1
                else:
                    raise ValueError("פעולה לא מוכרת")
            except ValueError as e:
                if "פעולה" in str(e):
                    raise
        self.hub.movies._home_hit = None
        return n

    def find_replace(self, find: str, repl: str, apply: bool = False, regex: bool = False, by: int = 0) -> dict:
        if not find.strip():
            raise ValueError("מה לחפש?")
        try:
            rx = re.compile(find if regex else re.escape(find), re.I)
        except re.error as e:
            raise ValueError(f"ביטוי לא תקין: {e}")
        hits = []
        for r in self.db.q("SELECT id, title FROM movies"):
            new = " ".join(rx.sub(repl, r["title"]).split())
            if new != r["title"] and new:
                hits.append({"id": r["id"], "old": r["title"], "new": new})
        if apply:
            for h in hits:
                self.hub.movies.admin.edit(h["id"], {"title": h["new"]}, by)
        return {"count": len(hits), "samples": hits[:25], "applied": bool(apply)}

    # ================================================================ release_notes_admin
    def notes(self) -> list[dict]:
        return self._q("SELECT * FROM release_notes ORDER BY id DESC LIMIT 20")

    def add_note(self, text: str, version: str = "") -> int:
        from .version import APP_VERSION
        text = text.strip()[:3000]
        if not text:
            raise ValueError("הטקסט ריק")
        return self.db.x("INSERT INTO release_notes(version,text,ts) VALUES(?,?,?)", ((version or APP_VERSION).strip()[:20], text, time.time()))

    def del_note(self, nid: int) -> None:
        self.db.x("DELETE FROM release_notes WHERE id=?", (nid,))

    def latest_note(self) -> dict | None:
        """The changelog popup shows the admin's note (a new note shows again, even in the same version)."""
        r = self.db.one("SELECT * FROM release_notes ORDER BY id DESC LIMIT 1")
        if not r:
            return None
        lines = [ln.rstrip() for ln in r["text"].splitlines() if ln.strip()]
        return {"version": f"{r['version']}·{r['id']}", "label": r["version"], "lines": lines[:40]}

    # ================================================================ link_health_scan
    def links(self) -> list[tuple[str, str, int]]:
        out = []
        for r in self.db.q("SELECT id, poster, backdrop FROM movies WHERE hidden=0 AND rvis(id) AND (poster LIKE 'http%' OR backdrop LIKE 'http%')"):
            for k in ("poster", "backdrop"):
                if (r[k] or "").startswith("http"):
                    out.append((r[k], "movie", r["id"]))
        for r in self.db.q("SELECT id, cover FROM music_tracks WHERE cover LIKE 'http%' AND status='ready'"):
            out.append((r["cover"], "song", r["id"]))
        if self._has("apk_builds"):
            for r in self.db.q("SELECT app_id, apk_url FROM apk_builds WHERE apk_url LIKE 'http%' GROUP BY app_id"):
                out.append((r["apk_url"], "apk", r["app_id"]))
        return out

    async def link_scan(self, limit: int = 1500, client=None) -> dict:
        import httpx
        urls = self.links()
        uniq: dict[str, tuple[str, int]] = {}
        for u, kind, ref in urls:
            uniq.setdefault(u, (kind, ref))
        items = list(uniq.items())[:limit]
        broken: list[dict] = []
        sem = asyncio.Semaphore(4)
        own = client is None
        client = client or httpx.AsyncClient(timeout=12, follow_redirects=True)
        self.db.meta_set("links:state", json.dumps({"running": True, "total": len(items), "done": 0, "ts": time.time()}))
        done = 0

        async def one(u, kind, ref):
            nonlocal done
            async with sem:
                try:
                    r = await client.head(u)
                    if r.status_code in (405, 403):
                        r = await client.get(u, headers={"Range": "bytes=0-0"})
                    code = r.status_code
                except Exception as e:  # noqa: BLE001
                    code = type(e).__name__
                if not (isinstance(code, int) and code < 400):
                    broken.append({"url": u, "kind": kind, "ref": ref, "code": code})
                done += 1
                if done % 50 == 0:
                    self.db.meta_set("links:state", json.dumps({"running": True, "total": len(items), "done": done, "ts": time.time()}))
                await asyncio.sleep(0.05)
        try:
            await asyncio.gather(*(one(u, k, r) for u, (k, r) in items))
        finally:
            if own:
                await client.aclose()
        res = {"running": False, "total": len(items), "done": done, "broken": broken[:300], "ts": time.time()}
        self.db.meta_set("links:state", json.dumps(res))
        return res

    def link_state(self) -> dict:
        try:
            return json.loads(self.db.meta_get("links:state", "") or "{}")
        except ValueError:
            return {}

    # ================================================================ view_as_user
    def view_target(self, viewer: int, header: str | None) -> int | None:
        if not header or not on("view_as_user") or not self.hub.is_admin(viewer):
            return None
        try:
            uid = int(header)
        except ValueError:
            return None
        return uid if self.db.one("SELECT 1 FROM users WHERE id=?", (uid,)) or uid == 0 else None

    # ================================================================ time_based_access
    def windows(self) -> dict:
        return {r["feature"]: {"days": r["days"], "start": r["start"], "end": r["end"]} for r in self.db.q("SELECT * FROM feature_windows")}

    def set_window(self, key: str, days: str, start: int, end: int) -> None:
        if not self.hub.core.reg.has(key):
            raise ValueError("תכונה לא מוכרת")
        days = "".join(sorted({d for d in days if d in "0123456"}))
        if not days:
            raise ValueError("בחר לפחות יום אחד")
        if not (0 <= start < 1440 and 0 < end <= 1440):
            raise ValueError("שעה לא תקינה")
        self.db.x("INSERT OR REPLACE INTO feature_windows(feature,days,start,end) VALUES(?,?,?,?)", (key, days, int(start), int(end)))
        self._wcache = None

    def del_window(self, key: str) -> None:
        self.db.x("DELETE FROM feature_windows WHERE feature=?", (key,))
        self._wcache = None

    _wcache: tuple[float, dict] | None = None

    def window_closed(self, uid: int | None, key: str) -> bool:
        """True when the feature has a time window and now is outside it (admins are never closed out)."""
        if not on("time_based_access"):
            return False
        now = time.time()
        if not self._wcache or now - self._wcache[0] > 30:
            self._wcache = (now, self.windows())
        w = self._wcache[1].get(key)
        if not w or (uid and self.hub.is_admin(uid)):
            return False
        from .community import now_il
        d = now_il()
        dow = str((d.weekday() + 1) % 7)                       # 0 = Sunday
        mins = d.hour * 60 + d.minute
        inside = (w["start"] <= mins < w["end"]) if w["start"] < w["end"] else (mins >= w["start"] or mins < w["end"])
        return not (dow in w["days"] and inside)

    # ================================================================ demo_mode
    def demo_on(self, uid: int | None) -> bool:
        return bool(uid) and on("demo_mode") and self.hub.is_admin(uid) and self.db.meta_get(f"demo:{uid}", "") == "1"

    def set_demo(self, uid: int, val: bool) -> None:
        self.db.meta_set(f"demo:{uid}", "1" if val else "")

    def demo(self, uid: int | None, obj):
        """demo_mode: every card in the answer (anything with an id and a title) gets a made-up name and no picture."""
        if not self.demo_on(uid):
            return obj
        if isinstance(obj, list):
            return [self.demo(uid, x) for x in obj]
        if isinstance(obj, dict):
            if "id" in obj and "title" in obj and isinstance(obj.get("title"), str):
                obj = self.demo_card(obj)
            return {k: (self.demo(uid, v) if isinstance(v, (list, dict)) else v) for k, v in obj.items()}
        return obj

    @staticmethod
    def demo_card(c: dict) -> dict:
        t, y = DEMO[int(c.get("id") or 0) % len(DEMO)]
        c = dict(c)
        c.update(title=t, year=y)
        for k in ("poster", "backdrop", "title_en", "orig_title", "overview"):
            if k in c:
                c[k] = ""
        return c

    # ================================================================ new_user_template, join_source
    def template(self) -> dict:
        try:
            return json.loads(self.db.meta_get("new_user_template", "") or "{}")
        except ValueError:
            return {}

    def set_template(self, data: dict) -> dict:
        t = {"tags": [str(x)[:24] for x in (data.get("tags") or [])][:6],
             "downloads": int(data["downloads"]) if str(data.get("downloads", "")).strip().lstrip("-").isdigit() else None,
             "songs": int(data["songs"]) if str(data.get("songs", "")).strip().lstrip("-").isdigit() else None,
             "notifs_off": [str(x)[:30] for x in (data.get("notifs_off") or [])][:20],
             "message": str(data.get("message") or "")[:1000]}
        self.db.meta_set("new_user_template", json.dumps(t, ensure_ascii=False))
        return t

    def on_new(self, uid: int, source: str) -> None:
        """A first visit (bot or app): where the user came from, and the admin's defaults for new users."""
        if on("join_source"):
            self.db.x("UPDATE users SET source=? WHERE id=?", (source[:60], uid), mark_dirty=False)
        if not on("new_user_template"):
            return
        t = self.template()
        if t.get("tags"):
            self.set_tags(uid, list(set(self.tags(uid)) | set(t["tags"])))
        if (t.get("downloads") is not None or t.get("songs") is not None) and on("personal_quota"):
            self.hub.admin.set_quota(uid, t.get("downloads"), t.get("songs"))
        if t.get("notifs_off"):
            self.db.x("INSERT OR REPLACE INTO notif_prefs(user_id,off) VALUES(?,?)", (uid, ",".join(t["notifs_off"])))

    @staticmethod
    def source_of(text: str, ref: int) -> str:
        if ref:
            return "invite"
        m = re.match(r"/start\s+(\S+)", text or "")
        if m:
            p = m.group(1)
            return "start:" + re.sub(r"[^\w\-]", "", p)[:40]
        return "direct"

    @staticmethod
    def source_label(src: str, ref_by: int = 0) -> str:
        if ref_by or src == "invite":
            return "🤝 הזמנה מחבר"
        if src.startswith("start:"):
            p = src[6:]
            if p.startswith("m") and p[1:].isdigit() or p.startswith(("mv_", "movie", "song", "s_", "pl_")):
                return "🔗 קישור משותף לכותר / שיר"
            return f"🔗 קישור ({p})"
        if src == "app":
            return "📱 האפליקציה"
        if src == "direct":
            return "🔎 חיפוש / ישירות"
        return "❔ לא ידוע"

    # ================================================================ admin_id_search
    def id_search(self, q: str) -> dict:
        q = q.strip()
        if not q or (len(q) < 3 and not q.lstrip("-").isdigit()):
            raise ValueError("קצר מדי")
        out: dict = {}
        num = int(q) if re.fullmatch(r"-?\d+", q) else None
        like = q if num is None else None
        if num is not None:
            out["users"] = self._q("SELECT id, name, username FROM users WHERE id=?", (num,))
            out["movies"] = self._q("SELECT id, title, year FROM movies WHERE id=? OR tmdb_id=?", (num, num))
            out["sources"] = self._q("SELECT s.id, s.movie_id, s.chat_id, s.msg_id, s.name, m.title FROM movie_sources s LEFT JOIN movies m ON m.id=s.movie_id "
                                     "WHERE s.id=? OR s.msg_id=? OR s.chat_id=? LIMIT 30", (num, num, num))
            out["songs"] = self._q("SELECT id, title, artist, chat_id, message_id FROM music_tracks WHERE id=? OR message_id=? OR deezer_id=? LIMIT 20",
                                   (num, num, num))
            out["files"] = self._q("SELECT id, name, chat_id, message_id FROM files WHERE id=? OR message_id=? LIMIT 20", (num, num))
            out["groups"] = self._q("SELECT chat_id, title FROM tg_groups WHERE chat_id=?", (num,))
        else:
            out["files"] = self._q("SELECT id, name, chat_id, message_id FROM files WHERE file_id=? OR file_unique_id=? LIMIT 20", (like, like))
            out["songs"] = self._q("SELECT id, title, artist, chat_id, message_id FROM music_tracks WHERE file_id=? OR file_unique_id=? OR yt_id=? LIMIT 20",
                                   (like, like, like))
            out["sources"] = self._q("SELECT s.id, s.movie_id, s.chat_id, s.msg_id, s.name, m.title FROM movie_sources s LEFT JOIN movies m ON m.id=s.movie_id "
                                     "WHERE s.ref=? LIMIT 20", (like,))
            if out["files"]:
                ids = [f["id"] for f in out["files"]]
                out["sources"] += self._q(f"SELECT s.id, s.movie_id, s.chat_id, s.msg_id, s.name, m.title FROM movie_sources s LEFT JOIN movies m ON "
                                          f"m.id=s.movie_id WHERE s.file_row IN ({','.join('?' * len(ids))})", tuple(ids))
        return {k: v for k, v in out.items() if v}

    # ================================================================ quick actions
    async def quick(self, action: str, uid: int, bot=None) -> str:
        if action not in QUICK:
            raise ValueError("פעולה לא מוכרת")
        if action == "catalog":
            self.hub.jobs.start_catalog(uid)
            return "עדכון הקטלוג התחיל (אפשר לראות בלוח המשימות)"
        if action == "scan_all":
            gx = getattr(self.hub, "groups", None)
            n = 0
            for r in self.db.q("SELECT chat_id FROM tg_groups"):
                if gx and on("group_pause") and gx.paused(r["chat_id"]):
                    continue
                try:
                    self.hub.jobs.start_sync(uid, str(r["chat_id"]))
                    n += 1
                except Exception as e:  # noqa: BLE001
                    log.warning("quick scan %s: %s", r["chat_id"], e)
            return f"התחילו {n} סריקות"
        if action == "backup":
            if not bot:
                raise ValueError("הבוט לא זמין")
            ok = await bot.send_backup(uid)
            return "💾 הגיבוי מתחיל — הוא יגיע אליך בטלגרם" if ok else "⏳ גיבוי כבר נשלח עכשיו"
        if action == "cache":
            from . import tmpclean
            self.hub.movies._home_hit = None
            sx = getattr(self.hub.movies, "searchx", None)
            if sx is not None:
                sx._sig = None                                   # the search index is rebuilt on the next search
            n, freed = await asyncio.to_thread(tmpclean.sweep, self.hub.s, 3600)
            return f"המטמון נוקה ({n} תיקיות זמניות, {freed // 2**20} MB)"
        res = await asyncio.to_thread(self.db.maintain, features.today())
        return f"התחזוקה הסתיימה: {res}"

    # ================================================================ log_download
    def log_text(self) -> str:
        from .admin_x import RING
        return "\n".join(f"{datetime.fromtimestamp(x['ts']).strftime('%Y-%m-%d %H:%M:%S')} {x['level']:<7} {x['name']}: {x['msg']}" for x in RING.buf)

    # ================================================================ send_success_rate
    def send_stat(self, ok: bool, err: Exception | None = None) -> None:
        if not on("send_success_rate"):
            return
        reason = ""
        if not ok:
            d = str(getattr(err, "description", err) or "").lower()
            reason = ("blocked" if "blocked" in d or "forbidden" in d or "deactivated" in d else
                      "deleted" if "not found" in d or "deleted" in d or "message to forward not found" in d or "wrong file" in d else
                      "big" if "too big" in d or "too large" in d else
                      "flood" if "too many requests" in d or "retry after" in d else
                      "network" if "timeout" in d or "connect" in d or "network" in d else "other")
        self.db.x("INSERT INTO send_stats(ok,reason,ts) VALUES(?,?,?)", (1 if ok else 0, reason, time.time()), mark_dirty=False)

    # ================================================================ statistics (wave 7 D)
    def stats(self) -> dict:
        out: dict = {}
        now = time.time()
        if on("top_watched") and self._has("sent_log"):
            def top(days):
                return self._q("SELECT m.id, m.title, COUNT(*) c, COUNT(DISTINCT s.user_id) users FROM sent_log s JOIN movies m ON m.id=s.movie_id "
                               "WHERE s.ts>? GROUP BY s.movie_id ORDER BY c DESC LIMIT 15", (now - days * 86400,))
            out["top_watched"] = {"week": top(7), "month": top(30)}
        if on("peak_hours"):
            grid = self.hub.admin.heatmap(30)
            out["peak_hours"] = [sum(row[h] for row in grid) for h in range(24)]
        if on("retention_chart"):
            out["retention"] = self.retention()
        if on("join_source"):
            c: dict[str, int] = {}
            for r in self.db.q("SELECT source, ref_by FROM users WHERE first_seen>?", (now - 90 * 86400,)):
                lab = self.source_label(r["source"] or "", r["ref_by"])
                c[lab] = c.get(lab, 0) + 1
            out["join_source"] = sorted(({"label": k, "n": v} for k, v in c.items()), key=lambda x: -x["n"])
        if on("top_searches") and self._has("search_log"):
            out["top_searches"] = self._q("SELECT q, COUNT(*) c, COUNT(DISTINCT user_id) users, SUM(n=0) zero FROM search_log WHERE ts>? "
                                          "GROUP BY q ORDER BY c DESC LIMIT 25", (now - 30 * 86400,))
        if on("wanted_no_file"):
            out["wanted"] = self.wanted()
        if on("send_success_rate"):
            rows = self.db.q("SELECT ok, reason, COUNT(*) c FROM send_stats WHERE ts>? GROUP BY ok, reason", (now - 30 * 86400,))
            tot = sum(r["c"] for r in rows)
            okn = sum(r["c"] for r in rows if r["ok"])
            out["send_rate"] = {"total": tot, "ok": okn, "rate": round(okn / tot * 100, 1) if tot else None,
                                "reasons": [{"reason": SEND_REASONS.get(r["reason"], r["reason"]), "n": r["c"]} for r in rows if not r["ok"]]}
        if on("cost_per_user"):
            cost = self.hub.admin.month_cost()
            act = self.db.one(f"SELECT COUNT(*) c FROM users WHERE last_seen>? AND {self.active_users_where()}", (now - 30 * 86400,))["c"]
            ai_users = self.db.one("SELECT COUNT(DISTINCT user_id) c FROM chat_log WHERE ts>? AND role='user'", (now - 30 * 86400,))["c"]
            out["cost_per_user"] = {"month_cost": cost, "active": act, "ai_users": ai_users,
                                    "per_active": round(cost / act, 4) if act else 0, "per_ai_user": round(cost / ai_users, 4) if ai_users else 0}
        if on("weekly_trends"):
            out["weekly"] = self.weekly()
        return out

    def retention(self) -> dict:
        """For users who joined in the last 90 days: how many were seen again at least 1 / 7 / 30 days after joining."""
        now = time.time()
        rows = self.db.q("SELECT first_seen, last_seen FROM users WHERE first_seen>?", (now - 90 * 86400,))
        res = {}
        for d in (1, 7, 30):
            base = [r for r in rows if r["first_seen"] <= now - d * 86400]
            back = [r for r in base if r["last_seen"] - r["first_seen"] >= d * 86400]
            res[str(d)] = {"base": len(base), "back": len(back), "pct": round(len(back) / len(base) * 100) if base else None}
        weeks = []
        for w in range(8, 0, -1):
            a, b = now - w * 7 * 86400, now - (w - 1) * 7 * 86400
            co = [r for r in rows if a <= r["first_seen"] < b]
            back = [r for r in co if r["last_seen"] - r["first_seen"] >= 7 * 86400]
            weeks.append({"week": datetime.fromtimestamp(a).strftime("%d.%m"), "joined": len(co), "back7": len(back),
                          "pct": round(len(back) / len(co) * 100) if co and b <= now - 7 * 86400 else None})
        res["cohorts"] = weeks
        return res

    def wanted(self) -> list[dict]:
        c: dict[str, dict] = {}
        if self._has("search_log"):
            for r in self.db.q("SELECT q, COUNT(*) n, COUNT(DISTINCT user_id) users FROM search_log WHERE n=0 AND ts>? GROUP BY q",
                               (time.time() - 60 * 86400,)):
                c[r["q"]] = {"q": r["q"], "searches": r["n"], "users": r["users"], "requests": 0}
        if self._has("movie_requests"):
            for r in self.db.q("SELECT lower(trim(query)) q, COUNT(*) n FROM movie_requests WHERE status='open' GROUP BY q"):
                x = c.setdefault(r["q"], {"q": r["q"], "searches": 0, "users": 0, "requests": 0})
                x["requests"] += r["n"]
        out = sorted(c.values(), key=lambda x: -(x["searches"] + 3 * x["requests"]))
        return out[:30]

    def weekly(self) -> list[dict]:
        now = time.time()
        a, b, c = now - 14 * 86400, now - 7 * 86400, now

        def cnt(sql, t0, t1):
            try:
                return self.db.one(sql, (t0, t1))["c"] or 0
            except Exception:  # noqa: BLE001
                return 0
        metrics = [("👋 משתמשים חדשים", "SELECT COUNT(*) c FROM users WHERE first_seen>=? AND first_seen<?"),
                   ("🎬 כותרים שנשלחו", "SELECT COUNT(*) c FROM sent_log WHERE ts>=? AND ts<?"),
                   ("👥 משתמשים פעילים", "SELECT COUNT(DISTINCT user_id) c FROM (SELECT user_id, ts FROM sent_log UNION ALL SELECT user_id, ts FROM chat_log "
                                       "WHERE role='user') WHERE ts>=? AND ts<?"),
                   ("🎵 השמעות", "SELECT COUNT(*) c FROM music_plays WHERE ts>=? AND ts<?"),
                   ("🔎 חיפושים", "SELECT COUNT(*) c FROM search_log WHERE ts>=? AND ts<?"),
                   ("🧠 הודעות לעוזר", "SELECT COUNT(*) c FROM chat_log WHERE role='user' AND ts>=? AND ts<?")]
        out = []
        for label, sql in metrics:
            prev, cur = cnt(sql, a, b), cnt(sql, b, c)
            out.append({"label": label, "prev": prev, "cur": cur, "delta": cur - prev, "pct": round((cur - prev) / prev * 100) if prev else None})
        return out

    def monthly_csv(self, month: str = "") -> tuple[bytes, str]:
        """monthly_report_export: one CSV (opens in Excel / Google Sheets) with the month's summary."""
        if not month:
            month = datetime.now().strftime("%Y-%m")
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError("חודש בפורמט YYYY-MM")
        start = datetime.strptime(month + "-01", "%Y-%m-%d")
        end = (start + timedelta(days=32)).replace(day=1)
        t0, t1 = start.timestamp(), end.timestamp()
        buf = io.StringIO()
        buf.write("﻿")
        w = csv.writer(buf)
        def safe(sql, a=(t0, t1)):
            try:
                return self.db.one(sql, a)["c"] or 0
            except Exception:  # noqa: BLE001
                return 0
        w.writerow(["דוח חודשי", month])
        w.writerow([])
        w.writerow(["מדד", "ערך"])
        rows = [("משתמשים חדשים", safe("SELECT COUNT(*) c FROM users WHERE first_seen>=? AND first_seen<?")),
                ("משתמשים פעילים", safe("SELECT COUNT(*) c FROM users WHERE last_seen>=? AND first_seen<?", (t0, t1))),
                ("כותרים שנשלחו", safe("SELECT COUNT(*) c FROM sent_log WHERE ts>=? AND ts<?")),
                ("השמעות שירים", safe("SELECT COUNT(*) c FROM music_plays WHERE ts>=? AND ts<?")),
                ("חיפושים", safe("SELECT COUNT(*) c FROM search_log WHERE ts>=? AND ts<?")),
                ("חיפושים בלי תוצאות", safe("SELECT COUNT(*) c FROM search_log WHERE n=0 AND ts>=? AND ts<?")),
                ("הודעות לעוזר", safe("SELECT COUNT(*) c FROM chat_log WHERE role='user' AND ts>=? AND ts<?")),
                ("כותרים חדשים בקטלוג", safe("SELECT COUNT(*) c FROM movies WHERE added>=? AND added<?")),
                ("עלות AI ($)", round(self.db.one("SELECT SUM(cost) c FROM usage_daily WHERE day>=? AND day<?",
                                                  (start.date().isoformat(), end.date().isoformat()))["c"] or 0, 4))]
        w.writerows(rows)
        w.writerow([])
        w.writerow(["הכי נשלחו", "פעמים"])
        if self._has("sent_log"):
            for r in self.db.q("SELECT m.title, COUNT(*) c FROM sent_log s JOIN movies m ON m.id=s.movie_id WHERE s.ts>=? AND s.ts<? "
                               "GROUP BY s.movie_id ORDER BY c DESC LIMIT 20", (t0, t1)):
                w.writerow([r["title"], r["c"]])
        w.writerow([])
        w.writerow(["חיפושים נפוצים", "פעמים"])
        if self._has("search_log"):
            for r in self.db.q("SELECT q, COUNT(*) c FROM search_log WHERE ts>=? AND ts<? GROUP BY q ORDER BY c DESC LIMIT 20", (t0, t1)):
                w.writerow([r["q"], r["c"]])
        return buf.getvalue().encode("utf-8"), f"report-{month}.csv"

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(60 + (hash(id(self)) % 20))
        while True:
            try:
                await self.due_broadcasts()
            except Exception as e:  # noqa: BLE001
                log.warning("admin loop: %s", e)
            await asyncio.sleep(60)
